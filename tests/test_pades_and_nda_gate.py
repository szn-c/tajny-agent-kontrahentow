"""Tests for PAdES/CMS PDF signature verification (DER + BER indefinite) and NDA gate."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

import httpx
import pytest
from asn1crypto import algos, cms
from asn1crypto import x509 as asn1_x509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from tak.config import ProjectConfig, initialize_project
from tak.core.nda_gate import (
    approve_nda_and_unlock_stage2,
    extract_pdf_identifiers,
    inspect_nda_return,
)
from tak.core.pades_verifier import verify_pdf_signatures
from tak.core.registry_client import RegistryClient
from tak.core.xlsx_registry import read_registry_rows


def _generate_self_signed_rsa(common_name: str = "Jan Kowalski") -> tuple:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "BudPol Sp. z o.o."),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _build_signed_pdf(
    body_text: str,
    key,
    cert: x509.Certificate,
    ber_indefinite: bool = False,
) -> bytes:
    """Create a valid PDF with embedded /ByteRange and PKCS#7 /Contents signature."""
    stream_text = f"BT /F1 12 Tf 72 720 Td ({body_text}) Tj ET".encode("latin-1")
    placeholder_hex_len = 8192

    # Build minimal PDF objects manually so offsets and /ByteRange are exact
    obj1 = b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    obj2 = b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
    obj3 = (
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R /Annots [6 0 R] >>\nendobj\n"
    )
    obj4 = b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    obj5 = (
        f"5 0 obj\n<< /Length {len(stream_text)} >>\nstream\n".encode("ascii")
        + stream_text
        + b"\nendstream\nendobj\n"
    )
    obj6 = (
        b"6 0 obj\n<< /Type /Annot /Subtype /Widget /FT /Sig /T (Signature1) "
        b"/Rect [0 0 0 0] /V 7 0 R >>\nendobj\n"
    )

    br_placeholder = b"/ByteRange [0000000000 0000000000 0000000000 0000000000]"
    obj7_prefix = b"7 0 obj\n<< /Type /Sig /Filter /Adobe.PPKLite /SubFilter /adbe.pkcs7.detached "
    obj7_mid = b" /Contents <"
    obj7_suffix = b"> >>\nendobj\n"

    header = b"%PDF-1.4\n"
    body_before_sig = header + obj1 + obj2 + obj3 + obj4 + obj5 + obj6 + obj7_prefix
    br_offset = len(body_before_sig)
    hex_start = br_offset + len(br_placeholder) + len(obj7_mid)
    contents_lt_offset = hex_start - 1
    hex_end = hex_start + placeholder_hex_len
    contents_gt_end = hex_end + 1

    dummy_obj7 = (
        obj7_prefix + br_placeholder + obj7_mid + (b"0" * placeholder_hex_len) + obj7_suffix
    )
    pdf_pre_xref = header + obj1 + obj2 + obj3 + obj4 + obj5 + obj6 + dummy_obj7

    # Cross-reference table
    offsets = [0]
    cursor = len(header)
    for o in (obj1, obj2, obj3, obj4, obj5, obj6):
        offsets.append(cursor)
        cursor += len(o)
    offsets.append(cursor)  # obj7

    xref_offset = len(pdf_pre_xref)
    xref_lines = [b"xref\n", f"0 {len(offsets)}\n".encode("ascii")]
    xref_lines.append(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        xref_lines.append(f"{off:010d} 00000 n \n".encode("ascii"))
    trailer = (
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("ascii")

    pdf_buf = bytearray(pdf_pre_xref + b"".join(xref_lines) + trailer)

    b0 = 0
    b1 = contents_lt_offset
    b2 = contents_gt_end
    b3 = len(pdf_buf) - b2
    real_br = f"/ByteRange [{b0} {b1} {b2} {b3}]".encode("ascii").ljust(len(br_placeholder), b" ")
    assert len(real_br) == len(br_placeholder)
    pdf_buf[br_offset : br_offset + len(br_placeholder)] = real_br

    digest = hashlib.sha256(bytes(pdf_buf[b0 : b0 + b1]) + bytes(pdf_buf[b2 : b2 + b3])).digest()

    signed_attrs = cms.CMSAttributes(
        [
            cms.CMSAttribute({"type": "content_type", "values": ["data"]}),
            cms.CMSAttribute({"type": "message_digest", "values": [digest]}),
            cms.CMSAttribute(
                {"type": "signing_time", "values": [cms.Time({"utc_time": datetime.now(UTC)})]}
            ),
        ],
        implicit=0,
    )
    attrs_for_signing = signed_attrs.untag().dump(force=True)
    sig_bytes = key.sign(attrs_for_signing, padding.PKCS1v15(), hashes.SHA256())

    asn1_cert = asn1_x509.Certificate.load(cert.public_bytes(serialization.Encoding.DER))
    signer_info = cms.SignerInfo(
        {
            "version": "v1",
            "sid": cms.SignerIdentifier(
                {
                    "issuer_and_serial_number": cms.IssuerAndSerialNumber(
                        {
                            "issuer": asn1_cert.issuer,
                            "serial_number": asn1_cert.serial_number,
                        }
                    )
                }
            ),
            "digest_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
            "signed_attrs": signed_attrs,
            "signature_algorithm": algos.SignedDigestAlgorithm({"algorithm": "sha256_rsa"}),
            "signature": sig_bytes,
        }
    )
    signed_data = cms.SignedData(
        {
            "version": "v1",
            "digest_algorithms": [algos.DigestAlgorithm({"algorithm": "sha256"})],
            "encap_content_info": cms.ContentInfo({"content_type": "data"}),
            "certificates": [cms.CertificateChoices({"certificate": asn1_cert})],
            "signer_infos": [signer_info],
        }
    )
    content_info = cms.ContentInfo(
        {
            "content_type": "signed_data",
            "content": signed_data,
        }
    )
    cms_der = content_info.dump(force=True)

    if ber_indefinite:
        # Wrap outer ContentInfo SEQUENCE (tag 0x30) in BER indefinite-length (0x80 ... 0x00 0x00)
        len_byte = cms_der[1]
        hdr_len = 2 if len_byte < 0x80 else 2 + (len_byte & 0x7F)
        cms_payload = b"\x30\x80" + cms_der[hdr_len:] + b"\x00\x00"
    else:
        cms_payload = cms_der

    hex_encoded = cms_payload.hex().encode("ascii")
    assert len(hex_encoded) <= placeholder_hex_len
    pdf_buf[hex_start:hex_end] = hex_encoded.ljust(placeholder_hex_len, b"0")
    return bytes(pdf_buf)


def test_verify_pdf_signatures_der_ber_tampered_and_unsigned() -> None:
    key, cert = _generate_self_signed_rsa("Jan Kowalski")

    pdf_der = _build_signed_pdf(
        "NDA KRS 0000006865 NIP 5252344078", key, cert, ber_indefinite=False
    )
    sigs_der = verify_pdf_signatures(pdf_der)
    assert len(sigs_der) == 1
    assert sigs_der[0].status == "VALID"
    assert sigs_der[0].integrity_ok is True
    assert sigs_der[0].crypto_ok is True
    assert sigs_der[0].ber_indefinite_length is False
    assert sigs_der[0].signer_name == "Jan Kowalski"
    assert sigs_der[0].signer_organization == "BudPol Sp. z o.o."

    # BER indefinite-length variant
    pdf_ber = _build_signed_pdf("NDA BER TEST", key, cert, ber_indefinite=True)
    sigs_ber = verify_pdf_signatures(pdf_ber)
    assert len(sigs_ber) == 1
    assert sigs_ber[0].status == "VALID"
    assert sigs_ber[0].ber_indefinite_length is True

    # Tamper 1 byte inside signed text
    tampered = pdf_der.replace(b"NDA KRS", b"NDA XRS", 1)
    sigs_bad = verify_pdf_signatures(tampered)
    assert sigs_bad[0].status == "INVALID"
    assert sigs_bad[0].integrity_ok is False

    # Unsigned PDF
    sigs_none = verify_pdf_signatures(b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n")
    assert sigs_none[0].status == "NO_SIGNATURE"


def test_nda_gate_inspect_from_eml_and_unlock_stage2(
    tmp_app_root: Path,
    sample_nda_config: ProjectConfig,
    sample_non_nda_config: ProjectConfig,
) -> None:
    key, cert = _generate_self_signed_rsa("Jan Kowalski")
    signed_pdf = _build_signed_pdf(
        "Umowa NDA - BudPol Sp. z o.o. KRS 0000006865 NIP 525-234-40-78 REGON 012345678",
        key,
        cert,
    )

    ids = extract_pdf_identifiers(signed_pdf)
    assert ids["krs"] == "0000006865"
    assert ids["nip"] == "5252344078"
    assert ids["regon"] == "012345678"

    # Wrap signed PDF in .eml reply
    reply = EmailMessage()
    reply["From"] = "oferty@budpol.pl"
    reply["To"] = "j.kowalski@naszafirma.pl"
    reply["Subject"] = "Re: [KON-01] Podpisane NDA"
    reply.set_content("W załączeniu podpisane NDA.", charset="utf-8")
    reply.add_attachment(
        signed_pdf, maintype="application", subtype="pdf", filename="nda_podpisane.pdf"
    )

    # Mock registry client
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "wykazpodatnikowvat.mf.gov.pl":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "requestId": "req-nda-1",
                        "subject": {
                            "name": "BUDPOL SP. Z O.O.",
                            "nip": "5252344078",
                            "statusVat": "Czynny",
                            "krs": "0000006865",
                            "representatives": [{"firstName": "Jan", "lastName": "Kowalski"}],
                        },
                    }
                },
            )
        if request.url.host == "api-krs.ms.gov.pl":
            return httpx.Response(
                200,
                json={
                    "odpis": {
                        "rodzaj": "Aktualny",
                        "dane": {
                            "dzial1": {"danePodmiotu": {"nazwa": "BUDPOL SP. Z O.O."}},
                            "dzial2": {
                                "reprezentacja": {
                                    "sposobReprezentacji": "KAŻDY CZŁONEK ZARZĄDU SAMODZIELNIE."
                                }
                            },
                        },
                    }
                },
            )
        return httpx.Response(404)

    db_path = tmp_app_root / "data" / "tak.db"
    reg_client = RegistryClient(
        db_path=db_path, http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    proj_dir = initialize_project(tmp_app_root / "projects", sample_nda_config)
    report = inspect_nda_return(
        file_bytes=reply.as_bytes(),
        filename="zwrotka_nda.eml",
        project_dir=proj_dir,
        config=sample_nda_config,
        registry_client=reg_client,
    )
    assert report["has_valid_signature"] is True
    assert report["archived_filename"].endswith(".pdf")
    assert "_NDA_" in report["archived_filename"]
    rep_rule = report["registry_profile"]["representation_rule"]
    assert rep_rule == "KAŻDY CZŁONEK ZARZĄDU SAMODZIELNIE."
    assert (proj_dir / sample_nda_config.nda_signed_dir / report["archived_filename"]).is_file()

    # Unlock Stage 2
    unlocked = approve_nda_and_unlock_stage2(
        project_dir=proj_dir,
        config=sample_nda_config,
        db_path=db_path,
        package_code="KON-01",
        company_name="BUDPOL SP. Z O.O.",
        recipient_email="oferty@budpol.pl",
        nip="5252344078",
        representation_basis="KRS jednoosobowo",
    )
    assert unlocked["ok"] is True
    assert Path(unlocked["draft_path"]).is_file()

    xlsx_rows = read_registry_rows(proj_dir / sample_nda_config.registry_xlsx_path)
    assert len(xlsx_rows) == 1
    assert xlsx_rows[0]["nda_status"] == "PASS"
    assert xlsx_rows[0]["stage"] == 2

    # Non-NDA project refuses NDA gate
    non_nda_dir = initialize_project(tmp_app_root / "projects", sample_non_nda_config)
    with pytest.raises(ValueError):
        inspect_nda_return(signed_pdf, "nda.pdf", non_nda_dir, sample_non_nda_config)
