"""Deterministic RFQ message auditor supporting both non-NDA and NDA project modes."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from tak.config import ProjectConfig, parse_date_flexible
from tak.core.msg_parser import ParsedMessage, strip_html_tags

AuditStatus = Literal["PASS", "WARN", "FAIL"]

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BRACKET_TOKEN_RE = re.compile(r"\[([^\[\]\r\n]{1,80})\]")
_GENERIC_PKG_RE = re.compile(r"\b([A-Z]{2,5}-\d{1,3})\b")
_DATE_RE = re.compile(r"\b(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})\b")


@dataclass
class AuditCheck:
    code: str
    label: str
    status: AuditStatus
    details: str


@dataclass
class AuditReport:
    source_filename: str
    status: AuditStatus
    requires_nda: bool
    package_code: str | None = None
    recipients_to: list[str] = field(default_factory=list)
    recipients_cc: list[str] = field(default_factory=list)
    attachments: list[dict[str, str | int]] = field(default_factory=list)
    checks: list[AuditCheck] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "source_filename": self.source_filename,
            "status": self.status,
            "requires_nda": self.requires_nda,
            "package_code": self.package_code,
            "recipients_to": self.recipients_to,
            "recipients_cc": self.recipients_cc,
            "attachments": self.attachments,
            "checks": [
                {
                    "code": c.code,
                    "label": c.label,
                    "status": c.status,
                    "details": c.details,
                }
                for c in self.checks
            ],
        }


def _extract_package_code(msg: ParsedMessage, config: ProjectConfig) -> tuple[str | None, bool]:
    configured_codes = [pkg.code.upper() for pkg in config.packages]
    search_space = f"{msg.subject}\n{msg.body_text}"

    for code in configured_codes:
        pattern = re.compile(rf"(?<![A-Z0-9]){re.escape(code)}(?![A-Z0-9])", re.IGNORECASE)
        if pattern.search(msg.subject):
            return code, True

    for code in configured_codes:
        pattern = re.compile(rf"(?<![A-Z0-9]){re.escape(code)}(?![A-Z0-9])", re.IGNORECASE)
        if pattern.search(search_space):
            return code, True

    generic = _GENERIC_PKG_RE.search(msg.subject.upper())
    if generic:
        return generic.group(1), False

    return None, False


def _extract_external_recipients(msg: ParsedMessage, config: ProjectConfig) -> list[str]:
    sender_domain = ""
    if "@" in config.sender_email:
        sender_domain = config.sender_email.split("@", 1)[1].strip().lower()

    found_emails: list[str] = []
    seen: set[str] = set()
    for raw in [*msg.to, *msg.cc]:
        matches = _EMAIL_RE.findall(raw)
        if matches:
            for addr in matches:
                domain = addr.split("@", 1)[1].lower()
                if sender_domain and domain == sender_domain:
                    continue
                key = addr.lower()
                if key not in seen:
                    seen.add(key)
                    found_emails.append(addr)
        else:
            cleaned = raw.strip()
            if cleaned and cleaned.lower() not in seen:
                seen.add(cleaned.lower())
                found_emails.append(cleaned)
    return found_emails


def audit_message(msg: ParsedMessage, config: ProjectConfig, stage: int = 1) -> AuditReport:
    checks: list[AuditCheck] = []
    combined_body = msg.body_text or strip_html_tags(msg.body_html)

    # 1. Package code detection
    package_code, is_configured = _extract_package_code(msg, config)
    if package_code and is_configured:
        checks.append(
            AuditCheck(
                code="package_code",
                label="Kod pakietu",
                status="PASS",
                details=f"Rozpoznano skonfigurowany pakiet: {package_code}.",
            )
        )
    elif package_code:
        checks.append(
            AuditCheck(
                code="package_code",
                label="Kod pakietu",
                status="WARN",
                details=(
                    f"Wykryto kod '{package_code}', ale brak go w konfiguracji projektu."
                ),
            )
        )
    else:
        checks.append(
            AuditCheck(
                code="package_code",
                label="Kod pakietu",
                status="WARN",
                details="Nie rozpoznano kodu pakietu w temacie ani treści wiadomości.",
            )
        )

    # 2. Recipient isolation (no bulk To/Cc exposing competitors)
    ext_recipients = _extract_external_recipients(msg, config)
    if len(ext_recipients) == 0:
        checks.append(
            AuditCheck(
                code="recipient_isolation",
                label="Izolacja adresatów",
                status="WARN",
                details="Brak zewnętrznego adresata w polach Do/DW.",
            )
        )
    elif len(ext_recipients) > 1:
        checks.append(
            AuditCheck(
                code="recipient_isolation",
                label="Izolacja adresatów",
                status="FAIL",
                details=(
                    f"Wykryto wielu zewnętrznych adresatów ({len(ext_recipients)}: "
                    f"{', '.join(ext_recipients)}) – ryzyko ujawnienia listy konkurentów."
                ),
            )
        )
    else:
        checks.append(
            AuditCheck(
                code="recipient_isolation",
                label="Izolacja adresatów",
                status="PASS",
                details=f"Pojedynczy adresat zewnętrzny: {ext_recipients[0]}.",
            )
        )

    # 3. Unfilled [...] placeholders
    allowed_tokens = {pkg.code.upper() for pkg in config.packages} | {"TAK"}
    if package_code:
        allowed_tokens.add(package_code.upper())

    found_placeholders: list[str] = []
    for match in _BRACKET_TOKEN_RE.finditer(f"{msg.subject}\n{combined_body}"):
        token = match.group(1).strip()
        upper = token.upper()
        if upper in allowed_tokens or _GENERIC_PKG_RE.fullmatch(upper):
            continue
        if token not in found_placeholders:
            found_placeholders.append(token)

    if found_placeholders:
        preview = ", ".join(f"[{t}]" for t in found_placeholders[:6])
        checks.append(
            AuditCheck(
                code="placeholders",
                label="Nieuzupełnione nawiasy [...]",
                status="FAIL",
                details=f"Wykryto nieuzupełnione placeholdery: {preview}.",
            )
        )
    else:
        checks.append(
            AuditCheck(
                code="placeholders",
                label="Nieuzupełnione nawiasy [...]",
                status="PASS",
                details="Brak nieuzupełnionych placeholderów [...].",
            )
        )

    # 4. Deadlines consistency check
    configured_dates = []
    offer_dt = parse_date_flexible(config.deadlines.offer_deadline)
    if offer_dt:
        configured_dates.append(offer_dt)
    if config.requires_nda:
        nda_dt = parse_date_flexible(config.deadlines.nda_deadline)
        if nda_dt:
            configured_dates.append(nda_dt)

    found_dates = []
    for raw_date in _DATE_RE.findall(combined_body):
        parsed = parse_date_flexible(raw_date)
        if parsed and parsed not in found_dates:
            found_dates.append(parsed)

    if configured_dates and found_dates:
        earliest_cfg = min(configured_dates)
        has_current = any(d in configured_dates for d in found_dates)
        older_dates = [d for d in found_dates if d < earliest_cfg]
        if not has_current and older_dates:
            checks.append(
                AuditCheck(
                    code="deadlines",
                    label="Aktualność terminów",
                    status="WARN",
                    details=(
                        "W treści wykryto daty wcześniejsze niż bieżące terminy projektu: "
                        f"{', '.join(d.strftime('%d.%m.%Y') for d in older_dates)}."
                    ),
                )
            )
        else:
            checks.append(
                AuditCheck(
                    code="deadlines",
                    label="Aktualność terminów",
                    status="PASS",
                    details="Daty w treści są spójne z aktualnymi terminami projektu.",
                )
            )
    else:
        checks.append(
            AuditCheck(
                code="deadlines",
                label="Aktualność terminów",
                status="PASS",
                details="Brak rozbieżnych dat w treści wiadomości.",
            )
        )

    # 5. Attachments inventory
    att_summary = [
        {"filename": att.filename, "size_bytes": att.size_bytes, "sha256": att.sha256}
        for att in msg.attachments
    ]
    checks.append(
        AuditCheck(
            code="attachments",
            label="Załączniki i SHA-256",
            status="PASS",
            details=(
                f"Liczba załączników: {len(msg.attachments)}"
                + (
                    f" ({', '.join(a.filename for a in msg.attachments)})."
                    if msg.attachments
                    else "."
                )
            ),
        )
    )

    # 6 & 7. NDA-only confidentiality controls (active ONLY when requires_nda=True and stage==1)
    if config.requires_nda and stage == 1:
        haystack = "\n".join(
            [
                msg.subject,
                msg.body_text,
                strip_html_tags(msg.body_html),
                *[att.filename for att in msg.attachments],
            ]
        ).lower()
        hits = [
            term.strip()
            for term in config.stage1_forbidden_terms
            if term.strip() and term.strip().lower() in haystack
        ]
        if hits:
            checks.append(
                AuditCheck(
                    code="forbidden_terms",
                    label="Czarna lista fraz poufnych (NDA)",
                    status="FAIL",
                    details=f"Wykryto zakazane frazy w Etapie 1: {', '.join(hits)}.",
                )
            )
        else:
            checks.append(
                AuditCheck(
                    code="forbidden_terms",
                    label="Czarna lista fraz poufnych (NDA)",
                    status="PASS",
                    details="Brak fraz z czarnej listy poufności.",
                )
            )

        if config.nda_reference_files:
            att_by_hash = {a.sha256.lower(): a for a in msg.attachments}
            att_by_name = {a.filename.lower(): a for a in msg.attachments}
            missing_or_bad: list[str] = []
            for ref in config.nda_reference_files:
                expected_hash = ref.sha256.lower()
                if expected_hash and expected_hash in att_by_hash:
                    continue
                named_att = att_by_name.get(ref.filename.lower())
                if named_att is not None:
                    if expected_hash and named_att.sha256.lower() != expected_hash:
                        missing_or_bad.append(
                            f"{ref.filename} (niezgodne SHA-256)"
                        )
                    elif not expected_hash:
                        continue
                else:
                    missing_or_bad.append(f"{ref.filename} (brak załącznika)")

            if missing_or_bad:
                checks.append(
                    AuditCheck(
                        code="nda_reference_files",
                        label="Wzorce NDA (SHA-256)",
                        status="FAIL",
                        details=f"Niezgodność plików wzorcowych NDA: {', '.join(missing_or_bad)}.",
                    )
                )
            else:
                checks.append(
                    AuditCheck(
                        code="nda_reference_files",
                        label="Wzorce NDA (SHA-256)",
                        status="PASS",
                        details=(
                            f"Wszystkie wzorce NDA ({len(config.nda_reference_files)}) "
                            "załączone z poprawnym SHA-256."
                        ),
                    )
                )

    if any(c.status == "FAIL" for c in checks):
        overall: AuditStatus = "FAIL"
    elif any(c.status == "WARN" for c in checks):
        overall = "WARN"
    else:
        overall = "PASS"

    return AuditReport(
        source_filename=msg.source_filename,
        status=overall,
        requires_nda=config.requires_nda,
        package_code=package_code,
        recipients_to=msg.to,
        recipients_cc=msg.cc,
        attachments=att_summary,
        checks=checks,
    )
