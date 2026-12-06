"""Tests for offline .eml and binary CFBF .msg parsing."""

from __future__ import annotations

import hashlib
from email.message import EmailMessage

import olefile
import pytest
from conftest import build_synthetic_msg

from tak.core.msg_parser import MessageParseError, parse_message_bytes


def test_parse_eml_with_attachments() -> None:
    msg = EmailMessage()
    msg["Subject"] = "[KON-01] Zapytanie ofertowe"
    msg["From"] = "Jan Kowalski <j.kowalski@naszafirma.pl>"
    msg["To"] = "Oferty BudMax <oferty@budmax.pl>"
    msg["Cc"] = "Biuro <biuro@naszafirma.pl>"
    msg.set_content("Dzień dobry,\nProsimy o ofertę do 20.12.2026.", charset="utf-8")
    payload = b"NDA-WZOR-BYTES"
    msg.add_attachment(
        payload,
        maintype="application",
        subtype="pdf",
        filename="NDA_Wzor.pdf",
    )

    parsed = parse_message_bytes(msg.as_bytes(), "zapytanie.eml")
    assert parsed.format == "eml"
    assert parsed.subject == "[KON-01] Zapytanie ofertowe"
    assert parsed.to == ["oferty@budmax.pl"]
    assert parsed.cc == ["biuro@naszafirma.pl"]
    assert "20.12.2026" in parsed.body_text
    assert len(parsed.attachments) == 1
    assert parsed.attachments[0].filename == "NDA_Wzor.pdf"
    assert parsed.attachments[0].sha256 == hashlib.sha256(payload).hexdigest()


def test_parse_binary_cfbf_msg_unicode_and_html_and_attachments() -> None:
    att_bytes = b"%PDF-1.4 synthetic nda file content"
    raw_msg = build_synthetic_msg(
        subject="[KON-01] Zaproszenie – żelbet",
        sender="j.kowalski@naszafirma.pl",
        to=["wycena@betonpol.pl"],
        cc=["kierownik@naszafirma.pl"],
        body_text="",
        body_html="<html><body><p>Termin składania ofert: <b>20.12.2026</b></p></body></html>",
        attachments=[("NDA_Wzorzec.pdf", att_bytes)],
    )
    assert olefile.isOleFile(raw_msg)

    parsed = parse_message_bytes(raw_msg, "wyslane.msg")
    assert parsed.format == "msg"
    assert parsed.subject == "[KON-01] Zaproszenie – żelbet"
    assert parsed.to == ["wycena@betonpol.pl"]
    assert parsed.cc == ["kierownik@naszafirma.pl"]
    assert "20.12.2026" in parsed.body_text
    assert len(parsed.attachments) == 1
    assert parsed.attachments[0].filename == "NDA_Wzorzec.pdf"
    assert parsed.attachments[0].sha256 == hashlib.sha256(att_bytes).hexdigest()


def test_parse_invalid_msg_raises_error() -> None:
    with pytest.raises(MessageParseError):
        parse_message_bytes(b"not-an-ole-file", "corrupt.msg")
