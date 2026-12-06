"""NDA return inspection, PDF archiving, KRS/NIP extraction, art. 104 KC gate, and Stage 2."""

from __future__ import annotations

import io
import re
from datetime import date
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from tak.config import ProjectConfig
from tak.core.contractor_service import ContractorService
from tak.core.msg_parser import parse_message_bytes
from tak.core.pades_verifier import verify_pdf_signatures
from tak.core.registry_client import (
    InvalidIdentifierError,
    RegistryClient,
    RegistryRateLimitError,
    RegistryUnavailableError,
    normalize_and_validate_krs,
    normalize_and_validate_nip,
)
from tak.core.template_engine import generate_eml_draft
from tak.core.xlsx_registry import RfqRegistryRow, upsert_rfq_rows

_KRS_RE = re.compile(r"\bKRS\s*(?:nr|numer|:)?\s*(\d{1,10})\b", re.IGNORECASE)
_NIP_RE = re.compile(
    r"\bNIP\s*(?:nr|numer|:)?\s*((?:PL\s*)?\d[\d\s\-]{8,14}\d)\b", re.IGNORECASE
)
_REGON_RE = re.compile(r"\bREGON\s*(?:nr|numer|:)?\s*(\d{9}(?:\d{5})?)\b", re.IGNORECASE)


def _safe_company_slug(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "Podwykonawca").strip()).strip("_")
    return cleaned[:48] or "Podwykonawca"


def extract_pdf_identifiers(pdf_bytes: bytes) -> dict[str, Any]:
    text_parts: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        for page in reader.pages:
            page_text = page.extract_text() or ""
            if page_text:
                text_parts.append(page_text)
    except Exception:
        pass

    full_text = "\n".join(text_parts)

    krs_val = ""
    for m in _KRS_RE.finditer(full_text):
        try:
            krs_val = normalize_and_validate_krs(m.group(1))
            break
        except InvalidIdentifierError:
            continue

    nip_val = ""
    for m in _NIP_RE.finditer(full_text):
        try:
            nip_val = normalize_and_validate_nip(m.group(1))
            break
        except InvalidIdentifierError:
            continue

    regon_val = ""
    m_regon = _REGON_RE.search(full_text)
    if m_regon:
        regon_val = m_regon.group(1)

    return {
        "nip": nip_val,
        "krs": krs_val,
        "regon": regon_val,
        "text_excerpt": full_text[:1000].strip(),
    }


def inspect_nda_return(
    file_bytes: bytes,
    filename: str,
    project_dir: Path,
    config: ProjectConfig,
    company_name: str = "",
    registry_client: RegistryClient | None = None,
    verify_registry: bool = True,
) -> dict[str, Any]:
    if not config.requires_nda:
        raise ValueError("Projekt działa w trybie bez NDA – bramka NDA jest nieaktywna.")

    ext = Path(filename).suffix.lower()
    pdf_bytes = file_bytes
    extracted_from_msg = ""
    sender_email = ""

    if ext in {".msg", ".eml"}:
        parsed_msg = parse_message_bytes(file_bytes, filename)
        sender_email = parsed_msg.sender
        pdf_atts = [a for a in parsed_msg.attachments if a.filename.lower().endswith(".pdf")]
        if not pdf_atts:
            raise ValueError(
                f"W wiadomości '{filename}' nie znaleziono żadnego załącznika PDF z NDA."
            )
        pdf_bytes = pdf_atts[0].content
        extracted_from_msg = pdf_atts[0].filename
    elif ext != ".pdf" and not file_bytes.lstrip().startswith(b"%PDF"):
        raise ValueError(
            f"Nieobsługiwany plik '{filename}'. Wgraj podpisane NDA jako .pdf, .msg lub .eml."
        )

    identifiers = extract_pdf_identifiers(pdf_bytes)
    signatures = [s.to_dict() for s in verify_pdf_signatures(pdf_bytes)]

    registry_profile = None
    registry_warning = ""
    if verify_registry and registry_client is not None and (
        identifiers["nip"] or identifiers["krs"]
    ):
        try:
            profile = registry_client.verify_company(
                nip=identifiers["nip"] or None,
                krs=identifiers["krs"] or None,
            )
            registry_profile = profile.model_dump(mode="json")
        except (InvalidIdentifierError, RegistryRateLimitError, RegistryUnavailableError) as exc:
            registry_warning = str(exc)

    resolved_company = (
        company_name.strip()
        or (registry_profile or {}).get("name", "")
        or Path(extracted_from_msg or filename).stem
    )

    nda_dir = project_dir / config.nda_signed_dir
    nda_dir.mkdir(parents=True, exist_ok=True)
    today_prefix = date.today().strftime("%Y-%m-%d")
    base_slug = _safe_company_slug(resolved_company)
    archive_path = nda_dir / f"{today_prefix}_NDA_{base_slug}.pdf"
    counter = 2
    while archive_path.exists():
        archive_path = nda_dir / f"{today_prefix}_NDA_{base_slug}_{counter}.pdf"
        counter += 1
    archive_path.write_bytes(pdf_bytes)

    has_valid_sig = any(s["status"] == "VALID" for s in signatures)
    checklist = [
        {
            "id": "pades_crypto",
            "label": "Ważny podpis elektroniczny (PAdES / kwalifikowany)",
            "ok": has_valid_sig,
        },
        {
            "id": "krs_representation",
            "label": (
                "Zgodność osoby podpisującej z reprezentacją KRS lub załączonym pełnomocnictwem "
                "(art. 104 KC)"
            ),
            "ok": False,
        },
        {
            "id": "nda_integrity",
            "label": "Treść NDA bez nieuzgodnionych skreśleń / zmian",
            "ok": False,
        },
    ]

    return {
        "archived_filename": archive_path.name,
        "archived_path": str(archive_path),
        "extracted_from_msg": extracted_from_msg,
        "sender_hint": sender_email,
        "resolved_company_name": resolved_company,
        "identifiers": identifiers,
        "signatures": signatures,
        "has_valid_signature": has_valid_sig,
        "registry_profile": registry_profile,
        "registry_warning": registry_warning,
        "checklist": checklist,
    }


def approve_nda_and_unlock_stage2(
    project_dir: Path,
    config: ProjectConfig,
    db_path: Path,
    package_code: str,
    company_name: str,
    recipient_email: str,
    nip: str = "",
    representation_basis: str = "KRS",
    notes: str = "",
) -> dict[str, Any]:
    if not config.requires_nda:
        raise ValueError("Projekt działa w trybie bez NDA – Etap 2 nie jest stosowany.")

    pkg_code = package_code.strip().upper()
    pkg = config.find_package(pkg_code)
    trade_name = pkg.name if pkg else pkg_code
    today_str = date.today().strftime("%Y-%m-%d")

    note_full = f"Reprezentacja: {representation_basis}".strip()
    if notes.strip():
        note_full = f"{note_full} | {notes.strip()}"

    registry_file = project_dir / config.registry_xlsx_path
    xlsx_report = upsert_rfq_rows(
        registry_file,
        [
            RfqRegistryRow(
                package_code=pkg_code,
                trade_name=trade_name,
                company_name=company_name.strip(),
                nip=nip.strip(),
                email=recipient_email.strip(),
                sent_at=today_str,
                stage=2,
                audit_status="PASS",
                nda_status="PASS",
                notes=note_full,
            )
        ],
        config=config,
    )

    contractor_svc = ContractorService(db_path)
    interaction_id = contractor_svc.record_rfq_interaction(
        project_code=config.project_code,
        package_code=pkg_code,
        company_name=company_name.strip(),
        email_sent_to=recipient_email.strip(),
        sent_at=today_str,
        stage=2,
        audit_status="PASS",
        nda_status="PASS",
        notes=note_full,
    )

    draft_path = generate_eml_draft(
        config=config,
        package_code=pkg_code,
        recipient_email=recipient_email.strip(),
        company_name=company_name.strip(),
        stage=2,
        output_dir=project_dir / config.drafts_dir,
    )

    return {
        "ok": True,
        "interaction_id": interaction_id,
        "xlsx_report": xlsx_report,
        "draft_path": str(draft_path),
        "draft_filename": draft_path.name,
    }
