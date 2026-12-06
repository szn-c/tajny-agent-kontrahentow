"""Cross-platform PDF (PAdES / CMS PKCS#7) signature verifier with BER indefinite-length support."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from asn1crypto import cms, core
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

SignatureStatus = Literal["VALID", "INVALID", "NO_SIGNATURE", "ERROR"]

_BYTE_RANGE_RE = re.compile(rb"/ByteRange\s*\[\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*\]")
_CONTENTS_RE = re.compile(rb"/Contents\s*<([0-9A-Fa-f\s]+)>")

_HASH_MAP = {
    "sha256": (hashlib.sha256, hashes.SHA256),
    "sha384": (hashlib.sha384, hashes.SHA384),
    "sha512": (hashlib.sha512, hashes.SHA512),
    "sha1": (hashlib.sha1, hashes.SHA1),
}


@dataclass
class PdfSignatureInfo:
    status: SignatureStatus
    integrity_ok: bool = False
    crypto_ok: bool = False
    signer_name: str = ""
    signer_organization: str = ""
    issuer_name: str = ""
    serial_number: str = ""
    signing_time: str = ""
    cert_valid_from: str = ""
    cert_valid_to: str = ""
    digest_algorithm: str = ""
    ber_indefinite_length: bool = False
    backend: str = "python-asn1crypto"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "integrity_ok": self.integrity_ok,
            "crypto_ok": self.crypto_ok,
            "signer_name": self.signer_name,
            "signer_organization": self.signer_organization,
            "issuer_name": self.issuer_name,
            "serial_number": self.serial_number,
            "signing_time": self.signing_time,
            "cert_valid_from": self.cert_valid_from,
            "cert_valid_to": self.cert_valid_to,
            "digest_algorithm": self.digest_algorithm,
            "ber_indefinite_length": self.ber_indefinite_length,
            "backend": self.backend,
            "warnings": self.warnings,
        }


def _check_ber_indefinite(obj: core.Asn1Value) -> bool:
    trailer = getattr(obj, "_trailer", b"")
    if trailer == b"\x00\x00":
        return True
    if isinstance(obj, (core.Sequence, core.SequenceOf, core.Set, core.SetOf)):
        try:
            for item in obj:
                child = obj[item] if isinstance(obj, (core.Sequence, core.Set)) else item
                if isinstance(child, core.Asn1Value) and _check_ber_indefinite(child):
                    return True
        except Exception:
            pass
    elif isinstance(obj, core.Choice):
        try:
            if _check_ber_indefinite(obj.chosen):
                return True
        except Exception:
            pass
    return False


def _match_signer_cert(
    signed_data: cms.SignedData, signer_info: cms.SignerInfo
) -> tuple[x509.Certificate | None, list[str]]:
    warnings: list[str] = []
    certs_raw = signed_data["certificates"]
    if not certs_raw:
        return None, ["Brak osadzonych certyfikatów w podpisie CMS."]

    parsed_certs: list[tuple[cms.CertificateChoices, x509.Certificate]] = []
    for cert_choice in certs_raw:
        if cert_choice.name != "certificate":
            continue
        asn1_cert = cert_choice.chosen
        der = asn1_cert.dump(force=True)
        parsed_certs.append((asn1_cert, x509.load_der_x509_certificate(der)))

    sid = signer_info["sid"]
    if sid.name == "issuer_and_serial_number":
        target_serial = sid.chosen["serial_number"].native
        target_issuer = sid.chosen["issuer"].native
        for asn1_cert, pyca_cert in parsed_certs:
            if (
                asn1_cert.serial_number == target_serial
                and asn1_cert.issuer.native == target_issuer
            ):
                return pyca_cert, warnings
    elif sid.name == "subject_key_identifier":
        target_ski = sid.chosen.native
        for asn1_cert, pyca_cert in parsed_certs:
            ski = getattr(asn1_cert, "subject_key_identifier_value", None)
            if ski is not None and ski.native == target_ski:
                return pyca_cert, warnings

    if len(parsed_certs) == 1:
        warnings.append("Dopasowano jedyny certyfikat z podpisu (brak ścisłego dopasowania SID).")
        return parsed_certs[0][1], warnings
    return None, ["Nie znaleziono certyfikatu podpisującego odpowiadającego polu SignerIdentifier."]


def _name_attr(name: x509.Name, oid: x509.ObjectIdentifier) -> str:
    attrs = name.get_attributes_for_oid(oid)
    return ", ".join(str(a.value) for a in attrs) if attrs else ""


def _verify_cryptography_sig(
    cert: x509.Certificate,
    sig_alg_name: str,
    signature_bytes: bytes,
    signed_data_bytes: bytes,
    hash_cls,
    sig_alg_obj,
) -> bool:
    pub_key = cert.public_key()
    alg_lower = (sig_alg_name or "").lower()

    try:
        if isinstance(pub_key, rsa.RSAPublicKey):
            if "pss" in alg_lower:
                salt_len = padding.PSS.MAX_LENGTH
                try:
                    params = sig_alg_obj["parameters"]
                    if params is not None and "salt_length" in params:
                        salt_len = int(params["salt_length"].native)
                except Exception:
                    salt_len = hash_cls().digest_size
                pub_key.verify(
                    signature_bytes,
                    signed_data_bytes,
                    padding.PSS(mgf=padding.MGF1(hash_cls()), salt_length=salt_len),
                    hash_cls(),
                )
            else:
                pub_key.verify(
                    signature_bytes,
                    signed_data_bytes,
                    padding.PKCS1v15(),
                    hash_cls(),
                )
            return True

        if isinstance(pub_key, ec.EllipticCurvePublicKey):
            pub_key.verify(signature_bytes, signed_data_bytes, ec.ECDSA(hash_cls()))
            return True
    except InvalidSignature:
        return False
    return False


def verify_with_windows_signedcms(sig_bytes: bytes) -> dict | None:
    """Optional Windows-only .NET SignedCms verification against system trust store."""
    if sys.platform != "win32":
        return None
    with tempfile.NamedTemporaryFile(suffix=".p7s", delete=False) as tf:
        tf.write(sig_bytes)
        tmp_path = Path(tf.name)
    try:
        ps_script = (
            "Add-Type -AssemblyName System.Security; "
            f"$b=[System.IO.File]::ReadAllBytes('{tmp_path}'); "
            "$cms=New-Object System.Security.Cryptography.Pkcs.SignedCms; "
            "$cms.Decode($b); "
            "$cms.CheckSignature($false); "
            "Write-Output 'WINDOWS_SIGNEDCMS_OK'"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return {
            "ok": proc.returncode == 0 and "WINDOWS_SIGNEDCMS_OK" in proc.stdout,
            "detail": (proc.stdout or proc.stderr).strip(),
        }
    except Exception:
        return None
    finally:
        tmp_path.unlink(missing_ok=True)


def _pair_byte_ranges_and_contents(
    pdf_bytes: bytes,
) -> list[tuple[tuple[int, int, int, int], bytes]]:
    byte_ranges = []
    for m in _BYTE_RANGE_RE.finditer(pdf_bytes):
        br = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
        byte_ranges.append((m.start(), br))

    contents_matches = []
    for m in _CONTENTS_RE.finditer(pdf_bytes):
        contents_matches.append((m.start(), m.end(), m.group(1)))

    pairs: list[tuple[tuple[int, int, int, int], bytes]] = []
    used_contents: set[int] = set()

    for br_pos, br in byte_ranges:
        b0, b1, b2, _b3 = br
        gap_start = b0 + b1
        gap_end = b2
        chosen_idx = None

        for idx, (c_start, c_end, _hex) in enumerate(contents_matches):
            if idx in used_contents:
                continue
            if gap_start <= c_start and c_end <= gap_end + 16:
                chosen_idx = idx
                break

        if chosen_idx is None and contents_matches:
            # Fallback to nearest unused /Contents
            candidates = [
                (abs(c_start - br_pos), idx)
                for idx, (c_start, _c_end, _hex) in enumerate(contents_matches)
                if idx not in used_contents
            ]
            if candidates:
                chosen_idx = min(candidates)[1]

        if chosen_idx is not None:
            used_contents.add(chosen_idx)
            hex_clean = re.sub(rb"\s+", b"", contents_matches[chosen_idx][2])
            if len(hex_clean) % 2 == 1:
                hex_clean += b"0"
            pairs.append((br, bytes.fromhex(hex_clean.decode("ascii"))))

    return pairs


def verify_pdf_signatures(pdf_bytes: bytes) -> list[PdfSignatureInfo]:
    pairs = _pair_byte_ranges_and_contents(pdf_bytes)
    if not pairs:
        return [
            PdfSignatureInfo(
                status="NO_SIGNATURE",
                warnings=["W pliku PDF nie wykryto elektronicznego podpisu (brak /ByteRange)."],
            )
        ]

    results: list[PdfSignatureInfo] = []
    now = datetime.now(UTC)

    for (b0, b1, b2, b3), cms_raw in pairs:
        warnings: list[str] = []
        if b0 < 0 or b1 <= 0 or b2 < b0 + b1 or b2 + b3 > len(pdf_bytes):
            results.append(
                PdfSignatureInfo(
                    status="ERROR",
                    warnings=["Nieprawidłowy zakres /ByteRange w pliku PDF."],
                )
            )
            continue

        try:
            content_info = cms.ContentInfo.load(cms_raw, strict=False)
            ber_indef = _check_ber_indefinite(content_info)
            if content_info["content_type"].native != "signed_data":
                raise ValueError(
                    f"Nieoczekiwany typ CMS: {content_info['content_type'].native}"
                )
            signed_data = content_info["content"]
            signer_infos = signed_data["signer_infos"]
            if not signer_infos:
                raise ValueError("Brak struktury SignerInfo w podpisie CMS.")
            signer_info = signer_infos[0]
        except Exception as exc:
            results.append(
                PdfSignatureInfo(
                    status="ERROR",
                    warnings=[f"Błąd dekodowania podpisu CMS/PKCS#7: {exc}"],
                )
            )
            continue

        digest_alg_name = str(signer_info["digest_algorithm"]["algorithm"].native).lower()
        if digest_alg_name not in _HASH_MAP:
            results.append(
                PdfSignatureInfo(
                    status="ERROR",
                    digest_algorithm=digest_alg_name,
                    ber_indefinite_length=ber_indef,
                    warnings=[f"Nieobsługiwany algorytm skrótu: {digest_alg_name}"],
                )
            )
            continue

        hashlib_fn, pyca_hash_cls = _HASH_MAP[digest_alg_name]
        signed_region = pdf_bytes[b0 : b0 + b1] + pdf_bytes[b2 : b2 + b3]
        computed_digest = hashlib_fn(signed_region).digest()

        cert, cert_warnings = _match_signer_cert(signed_data, signer_info)
        warnings.extend(cert_warnings)

        signed_attrs = signer_info["signed_attrs"]
        integrity_ok = False
        signing_time_str = ""
        data_to_verify = signed_region

        if signed_attrs.native is not None:
            msg_digest_val = None
            for attr in signed_attrs:
                attr_type = attr["type"].native
                if attr_type == "message_digest":
                    msg_digest_val = attr["values"][0].native
                elif attr_type == "signing_time":
                    st_val = attr["values"][0].native
                    if isinstance(st_val, datetime):
                        signing_time_str = st_val.astimezone(UTC).isoformat()
            integrity_ok = msg_digest_val == computed_digest
            # RFC 5652 section 5.4: re-tag implicit [0] (0xA0) -> universal SET (0x31) in DER
            data_to_verify = signed_attrs.untag().dump(force=True)
        else:
            integrity_ok = True

        crypto_ok = False
        signer_name = ""
        signer_org = ""
        issuer_name = ""
        serial_number = ""
        valid_from = ""
        valid_to = ""

        if cert is not None:
            signer_name = _name_attr(cert.subject, x509.oid.NameOID.COMMON_NAME)
            signer_org = _name_attr(cert.subject, x509.oid.NameOID.ORGANIZATION_NAME)
            issuer_name = _name_attr(cert.issuer, x509.oid.NameOID.COMMON_NAME)
            serial_number = format(cert.serial_number, "x").upper()
            valid_from = cert.not_valid_before_utc.isoformat()
            valid_to = cert.not_valid_after_utc.isoformat()

            if now < cert.not_valid_before_utc or now > cert.not_valid_after_utc:
                warnings.append(
                    f"Certyfikat poza okresem ważności ({valid_from[:10]} – {valid_to[:10]})."
                )

            sig_alg_obj = signer_info["signature_algorithm"]
            sig_alg_name = str(sig_alg_obj["algorithm"].native)
            sig_bytes = signer_info["signature"].native
            crypto_ok = _verify_cryptography_sig(
                cert=cert,
                sig_alg_name=sig_alg_name,
                signature_bytes=sig_bytes,
                signed_data_bytes=data_to_verify,
                hash_cls=pyca_hash_cls,
                sig_alg_obj=sig_alg_obj,
            )

        if not integrity_ok:
            warnings.append("Skrót dokumentu nie zgadza się z /ByteRange (dokument zmodyfikowany).")
        if cert is not None and not crypto_ok:
            warnings.append("Weryfikacja kryptograficzna podpisu nie powiodła się.")

        status: SignatureStatus = "VALID" if (integrity_ok and crypto_ok) else "INVALID"
        backend = "python-asn1crypto"
        if sys.platform == "win32" and status == "VALID":
            win_res = verify_with_windows_signedcms(content_info.dump(force=True))
            if win_res is not None:
                backend = "python-asn1crypto+windows-signedcms"
                if not win_res["ok"]:
                    warnings.append(
                        f"Windows SignedCms (łańcuch zaufania): {win_res['detail']}"
                    )

        results.append(
            PdfSignatureInfo(
                status=status,
                integrity_ok=integrity_ok,
                crypto_ok=crypto_ok,
                signer_name=signer_name,
                signer_organization=signer_org,
                issuer_name=issuer_name,
                serial_number=serial_number,
                signing_time=signing_time_str,
                cert_valid_from=valid_from,
                cert_valid_to=valid_to,
                digest_algorithm=digest_alg_name.upper(),
                ber_indefinite_length=ber_indef,
                backend=backend,
                warnings=warnings,
            )
        )

    return results
