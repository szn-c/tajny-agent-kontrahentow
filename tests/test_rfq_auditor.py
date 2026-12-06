"""Tests for deterministic RFQ auditor in both non-NDA and NDA modes."""

from __future__ import annotations

import hashlib

from tak.config import NdaReferenceFile, ProjectConfig
from tak.core.msg_parser import ParsedAttachment, ParsedMessage
from tak.core.rfq_auditor import audit_message


def test_non_nda_mode_skips_nda_checks_and_passes(sample_non_nda_config: ProjectConfig) -> None:
    msg = ParsedMessage(
        source_filename="std.eml",
        format="eml",
        subject="[KON-01] Zapytanie ofertowe – Hala Magazynowa Poznań",
        sender="j.kowalski@naszafirma.pl",
        to=["oferty@betonpol.pl"],
        cc=["kolega@naszafirma.pl"],  # same domain ignored
        body_text="Zapraszamy do wyceny. Termin składania ofert: 20.12.2026.",
    )
    report = audit_message(msg, sample_non_nda_config, stage=1)
    assert report.status == "PASS"
    assert report.package_code == "KON-01"
    check_codes = {c.code for c in report.checks}
    assert "forbidden_terms" not in check_codes
    assert "nda_reference_files" not in check_codes


def test_non_nda_mode_still_catches_bulk_recipients_and_placeholders(
    sample_non_nda_config: ProjectConfig,
) -> None:
    msg = ParsedMessage(
        source_filename="bad.eml",
        format="eml",
        subject="[KON-01] Zapytanie",
        to=["firma1@a.pl", "firma2@b.pl"],
        body_text="Witamy [NAZWA FIRMY], termin: 20.12.2026.",
    )
    report = audit_message(msg, sample_non_nda_config, stage=1)
    assert report.status == "FAIL"
    statuses = {c.code: c.status for c in report.checks}
    assert statuses["recipient_isolation"] == "FAIL"
    assert statuses["placeholders"] == "FAIL"


def test_nda_mode_enforces_forbidden_terms_and_sha256(sample_nda_config: ProjectConfig) -> None:
    nda_bytes = b"wzorzec-nda-pdf"
    nda_hash = hashlib.sha256(nda_bytes).hexdigest()
    sample_nda_config.nda_reference_files = [
        NdaReferenceFile(filename="NDA.pdf", sha256=nda_hash)
    ]

    # Case 1: forbidden term present + missing NDA attachment
    leaking_msg = ParsedMessage(
        source_filename="leak.eml",
        format="eml",
        subject="[KON-01] Zapytanie",
        to=["oferty@podwykonawca.pl"],
        body_text="Dotyczy inwestycji Tajny Obiekt na dz. 123/4. Termin: 14.12.2026.",
    )
    leak_report = audit_message(leaking_msg, sample_nda_config, stage=1)
    assert leak_report.status == "FAIL"
    statuses = {c.code: c.status for c in leak_report.checks}
    assert statuses["forbidden_terms"] == "FAIL"
    assert statuses["nda_reference_files"] == "FAIL"

    # Case 2: clean Stage 1 message with exact NDA attachment
    clean_msg = ParsedMessage(
        source_filename="clean.eml",
        format="eml",
        subject="[KON-01] Zaproszenie do ofertowania (Etap 1)",
        to=["oferty@podwykonawca.pl"],
        body_text="Termin zwrotu NDA: 14.12.2026. Termin składania ofert: 28.12.2026.",
        attachments=[
            ParsedAttachment(
                filename="NDA.pdf",
                size_bytes=len(nda_bytes),
                sha256=nda_hash,
                content=nda_bytes,
            )
        ],
    )
    clean_report = audit_message(clean_msg, sample_nda_config, stage=1)
    assert clean_report.status == "PASS"
