"""Offline parser for Outlook .msg (CFBF via olefile) and .eml email messages."""

from __future__ import annotations

import email
import email.policy
import hashlib
import html
import io
import re
import struct
from dataclasses import dataclass, field
from email.utils import getaddresses
from pathlib import Path

import olefile


class MessageParseError(Exception):
    """Raised when an .msg or .eml file cannot be parsed."""


@dataclass
class ParsedAttachment:
    filename: str
    size_bytes: int
    sha256: str
    content: bytes


@dataclass
class ParsedMessage:
    source_filename: str
    format: str
    subject: str = ""
    sender: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    body_text: str = ""
    body_html: str = ""
    attachments: list[ParsedAttachment] = field(default_factory=list)


_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"[ \t]+\n|\n{3,}")


def strip_html_tags(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return _WHITESPACE_RE.sub("\n", cleaned).strip()


def _split_address_strings(raw: str) -> list[str]:
    if not raw:
        return []
    pairs = getaddresses([raw])
    out: list[str] = []
    seen: set[str] = set()
    for name, addr in pairs:
        value = addr.strip() if addr.strip() else name.strip()
        if not value:
            continue
        key = value.lower()
        if key not in seen:
            seen.add(key)
            out.append(value)
    if not out:
        for part in re.split(r"[;,]+", raw):
            part_clean = part.strip()
            if part_clean and part_clean.lower() not in seen:
                seen.add(part_clean.lower())
                out.append(part_clean)
    return out


def parse_eml_bytes(data: bytes, filename: str) -> ParsedMessage:
    try:
        msg = email.message_from_bytes(data, policy=email.policy.default)
    except Exception as exc:
        raise MessageParseError(f"Nie udało się odczytać pliku .eml ({filename}): {exc}") from exc

    subject = str(msg.get("Subject") or "").strip()
    sender = str(msg.get("From") or "").strip()

    to_raw = msg.get_all("To", [])
    cc_raw = msg.get_all("Cc", [])
    to_list = _split_address_strings(", ".join(str(v) for v in to_raw))
    cc_list = _split_address_strings(", ".join(str(v) for v in cc_raw))

    body_text_parts: list[str] = []
    body_html_parts: list[str] = []
    attachments: list[ParsedAttachment] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disposition = str(part.get_content_disposition() or "").lower()
            att_name = part.get_filename()
            content_type = (part.get_content_type() or "").lower()
            payload = part.get_payload(decode=True)
            if payload is None:
                raw_payload = part.get_payload()
                payload = (
                    raw_payload.encode("utf-8", errors="replace")
                    if isinstance(raw_payload, str)
                    else b""
                )

            if att_name or disposition == "attachment":
                name_clean = str(att_name or f"attachment_{len(attachments) + 1}").strip()
                attachments.append(
                    ParsedAttachment(
                        filename=name_clean,
                        size_bytes=len(payload),
                        sha256=hashlib.sha256(payload).hexdigest().lower(),
                        content=payload,
                    )
                )
            elif content_type == "text/plain":
                charset = part.get_content_charset() or "utf-8"
                body_text_parts.append(payload.decode(charset, errors="replace"))
            elif content_type == "text/html":
                charset = part.get_content_charset() or "utf-8"
                body_html_parts.append(payload.decode(charset, errors="replace"))
    else:
        content_type = (msg.get_content_type() or "").lower()
        payload = msg.get_payload(decode=True) or b""
        charset = msg.get_content_charset() or "utf-8"
        decoded = payload.decode(charset, errors="replace")
        if content_type == "text/html":
            body_html_parts.append(decoded)
        else:
            body_text_parts.append(decoded)

    body_html = "\n".join(body_html_parts).strip()
    body_text = "\n".join(body_text_parts).strip()
    if not body_text and body_html:
        body_text = strip_html_tags(body_html)

    return ParsedMessage(
        source_filename=filename,
        format="eml",
        subject=subject,
        sender=sender,
        to=to_list,
        cc=cc_list,
        body_text=body_text,
        body_html=body_html,
        attachments=attachments,
    )


def _read_ole_stream(ole: olefile.OleFileIO, path: list[str]) -> bytes | None:
    if ole.exists(path):
        with ole.openstream(path) as stream:
            return stream.read()
    return None


def _decode_mapi_string(
    ole: olefile.OleFileIO, prefix: list[str], prop_id: str
) -> str:
    unicode_data = _read_ole_stream(ole, [*prefix, f"__substg1.0_{prop_id}001F"])
    if unicode_data is not None:
        return unicode_data.decode("utf-16-le", errors="replace").rstrip("\x00").strip()

    ansi_data = _read_ole_stream(ole, [*prefix, f"__substg1.0_{prop_id}001E"])
    if ansi_data is not None:
        for enc in ("utf-8", "cp1250", "latin-1"):
            try:
                return ansi_data.decode(enc).rstrip("\x00").strip()
            except UnicodeDecodeError:
                continue
        return ansi_data.decode("utf-8", errors="replace").rstrip("\x00").strip()
    return ""


def _read_msg_recipient_type(ole: olefile.OleFileIO, prefix: list[str]) -> int:
    props = _read_ole_stream(ole, [*prefix, "__properties_version1.0"])
    if not props or len(props) < 24:
        return 1
    # Recipient storage properties header is 8 bytes, followed by 16-byte property entries.
    offset = 8
    while offset + 16 <= len(props):
        prop_tag, _flags, val_low, _val_high = struct.unpack_from("<IIII", props, offset)
        if prop_tag == 0x0C150003:  # PR_RECIPIENT_TYPE
            return val_low
        offset += 16
    return 1


def parse_msg_bytes(data: bytes, filename: str) -> ParsedMessage:
    if not olefile.isOleFile(io.BytesIO(data)):
        raise MessageParseError(f"Plik '{filename}' nie jest prawidłowym kontenerem CFBF (.msg).")

    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception as exc:
        raise MessageParseError(f"Nie udało się otworzyć pliku .msg ({filename}): {exc}") from exc

    try:
        subject = _decode_mapi_string(ole, [], "0037")
        sender = (
            _decode_mapi_string(ole, [], "0C1F")
            or _decode_mapi_string(ole, [], "5D01")
            or _decode_mapi_string(ole, [], "0C1A")
        )
        body_text = _decode_mapi_string(ole, [], "1000")

        body_html = ""
        html_bytes = _read_ole_stream(ole, ["__substg1.0_10130102"])
        if html_bytes is not None:
            for enc in ("utf-8", "cp1250", "latin-1"):
                try:
                    body_html = html_bytes.decode(enc).rstrip("\x00").strip()
                    break
                except UnicodeDecodeError:
                    continue
        if not body_html:
            body_html = _decode_mapi_string(ole, [], "1013")

        if not body_text and body_html:
            body_text = strip_html_tags(body_html)

        to_list: list[str] = []
        cc_list: list[str] = []
        seen_to: set[str] = set()
        seen_cc: set[str] = set()

        recip_dirs = sorted(
            {
                entry[0]
                for entry in ole.listdir(streams=False, storages=True)
                if len(entry) == 1 and entry[0].startswith("__recip_version1.0_")
            }
        )
        for recip_dir in recip_dirs:
            prefix = [recip_dir]
            addr = (
                _decode_mapi_string(ole, prefix, "39FE")
                or _decode_mapi_string(ole, prefix, "3003")
                or _decode_mapi_string(ole, prefix, "3001")
            )
            if not addr:
                continue
            rtype = _read_msg_recipient_type(ole, prefix)
            key = addr.lower()
            if rtype == 2:
                if key not in seen_cc:
                    seen_cc.add(key)
                    cc_list.append(addr)
            else:
                if key not in seen_to:
                    seen_to.add(key)
                    to_list.append(addr)

        if not to_list:
            for addr in _split_address_strings(_decode_mapi_string(ole, [], "0E04")):
                if addr.lower() not in seen_to:
                    seen_to.add(addr.lower())
                    to_list.append(addr)

        if not cc_list:
            for addr in _split_address_strings(_decode_mapi_string(ole, [], "0E03")):
                if addr.lower() not in seen_cc:
                    seen_cc.add(addr.lower())
                    cc_list.append(addr)

        attach_dirs = sorted(
            {
                entry[0]
                for entry in ole.listdir(streams=False, storages=True)
                if len(entry) == 1 and entry[0].startswith("__attach_version1.0_")
            }
        )
        attachments: list[ParsedAttachment] = []
        for idx, attach_dir in enumerate(attach_dirs, start=1):
            prefix = [attach_dir]
            att_name = (
                _decode_mapi_string(ole, prefix, "3707")
                or _decode_mapi_string(ole, prefix, "3704")
                or f"attachment_{idx}.bin"
            )
            att_data = _read_ole_stream(ole, [*prefix, "__substg1.0_37010102"]) or b""
            attachments.append(
                ParsedAttachment(
                    filename=att_name,
                    size_bytes=len(att_data),
                    sha256=hashlib.sha256(att_data).hexdigest().lower(),
                    content=att_data,
                )
            )

        return ParsedMessage(
            source_filename=filename,
            format="msg",
            subject=subject,
            sender=sender,
            to=to_list,
            cc=cc_list,
            body_text=body_text,
            body_html=body_html,
            attachments=attachments,
        )
    finally:
        ole.close()


def parse_message_bytes(data: bytes, filename: str) -> ParsedMessage:
    ext = Path(filename).suffix.lower()
    if ext == ".eml":
        return parse_eml_bytes(data, filename)
    if ext == ".msg":
        return parse_msg_bytes(data, filename)
    if olefile.isOleFile(io.BytesIO(data)):
        return parse_msg_bytes(data, filename)
    raise MessageParseError(
        f"Nieobsługiwany format wiadomości '{filename}'. Oczekiwano pliku .msg lub .eml."
    )


def parse_message_file(path: Path) -> ParsedMessage:
    if not path.is_file():
        raise FileNotFoundError(f"Brak pliku wiadomości: {path}")
    return parse_message_bytes(path.read_bytes(), path.name)
