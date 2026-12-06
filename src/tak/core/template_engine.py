"""Bulk .docx template deadline updater/validator and Outlook .eml draft generator."""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from email.message import EmailMessage
from pathlib import Path

from docx import Document
from lxml import etree

from tak.config import ProjectConfig


class TemplateValidationError(Exception):
    """Raised when a modified .docx fails XML, structure, or confidentiality validation."""


def create_starter_docx_templates(templates_dir: Path, config: ProjectConfig) -> list[Path]:
    templates_dir.mkdir(parents=True, exist_ok=True)
    target = templates_dir / "Zapytanie_Ofertowe_Szablon.docx"

    doc = Document()
    doc.add_heading(f"Zapytanie ofertowe ({config.project_code})", level=1)

    offer_dl = config.deadlines.offer_deadline_pl() or "do ustalenia"
    nda_dl = config.deadlines.nda_deadline_pl() or "do ustalenia"

    if config.requires_nda:
        doc.add_heading("ETAP 1 – Zaproszenie i NDA", level=2)
        doc.add_paragraph(
            "Szanowni Państwo,\n"
            "zwracamy się z prośbą o wstępne potwierdzenie zainteresowania realizacją pakietu "
            "branżowego oraz podpisanie załączonej umowy o zachowaniu poufności (NDA)."
        )
        doc.add_paragraph(f"Termin zwrotu NDA: {nda_dl}")
        doc.add_paragraph(f"Termin składania ofert: {offer_dl}")

        table = doc.add_table(rows=3, cols=2)
        table.cell(0, 0).text = "Kamień milowy"
        table.cell(0, 1).text = "Termin"
        table.cell(1, 0).text = "Termin zwrotu NDA"
        table.cell(1, 1).text = nda_dl
        table.cell(2, 0).text = "Termin składania ofert"
        table.cell(2, 1).text = offer_dl

        doc.add_heading("ETAP 2 – Dokumentacja przetargowa (po podpisaniu NDA)", level=2)
        doc.add_paragraph(
            f"Projekt: {config.project_name}\n"
            f"Dokumentacja zostanie udostępniona po weryfikacji podpisanego NDA. "
            f"Ostateczny termin składania ofert: {offer_dl}."
        )
    else:
        doc.add_heading("ETAP 1 – Zapytanie ofertowe", level=2)
        doc.add_paragraph(
            f"Szanowni Państwo,\n"
            f"zapraszamy do złożenia oferty podwykonawczej dla projektu {config.project_name}."
        )
        doc.add_paragraph(f"Termin składania ofert: {offer_dl}")

        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Kamień milowy"
        table.cell(0, 1).text = "Termin"
        table.cell(1, 0).text = "Termin składania ofert"
        table.cell(1, 1).text = offer_dl

    doc.save(target)
    return [target]


def _validate_docx_file(
    path: Path,
    expected_row_counts: list[int],
    config: ProjectConfig,
) -> None:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise TemplateValidationError(f"Uszkodzony ZIP w '{path.name}': {bad}")
            for name in zf.namelist():
                if name.endswith((".xml", ".rels")):
                    try:
                        etree.fromstring(zf.read(name))
                    except etree.XMLSyntaxError as exc:
                        raise TemplateValidationError(
                            f"Błąd XML w '{path.name}' ({name}): {exc}"
                        ) from exc
    except zipfile.BadZipFile as exc:
        raise TemplateValidationError(f"Nieprawidłowy plik .docx '{path.name}': {exc}") from exc

    check_doc = Document(path)
    actual_counts = [len(t.rows) for t in check_doc.tables]
    if actual_counts != expected_row_counts:
        raise TemplateValidationError(
            f"Niespójna liczba wierszy tabel w '{path.name}': "
            f"oczekiwano {expected_row_counts}, otrzymano {actual_counts}."
        )

    if config.requires_nda and config.stage1_forbidden_terms:
        stage1_lines: list[str] = []
        for p in check_doc.paragraphs:
            if "ETAP 2" in p.text.upper():
                break
            stage1_lines.append(p.text)
        stage1_text = "\n".join(stage1_lines).lower()
        hits = [
            term.strip()
            for term in config.stage1_forbidden_terms
            if term.strip() and term.strip().lower() in stage1_text
        ]
        if hits:
            raise TemplateValidationError(
                f"W części Etapu 1 szablonu '{path.name}' wykryto frazy poufne: {', '.join(hits)}"
            )


def _replace_deadline_text(text: str, new_offer: str, new_nda: str) -> tuple[str, bool]:
    updated = text
    changed = False

    if new_offer and re.search(r"termin\s+składania\s+ofert\s*:", updated, re.IGNORECASE):
        offer_re = (
            r"(termin\s+składania\s+ofert\s*:\s*)"
            r"(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2}|do ustalenia)"
        )
        updated_next = re.sub(
            offer_re,
            rf"\g<1>{new_offer}",
            updated,
            flags=re.IGNORECASE,
        )
        if updated_next != updated:
            updated = updated_next
            changed = True

    if new_nda and re.search(r"termin\s+zwrotu\s+nda\s*:", updated, re.IGNORECASE):
        updated_next = re.sub(
            r"(termin\s+zwrotu\s+nda\s*:\s*)(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2}|do ustalenia)",
            rf"\g<1>{new_nda}",
            updated,
            flags=re.IGNORECASE,
        )
        if updated_next != updated:
            updated = updated_next
            changed = True

    return updated, changed


def update_docx_deadlines(templates_dir: Path, config: ProjectConfig) -> list[dict]:
    if not templates_dir.is_dir():
        return []

    new_offer = config.deadlines.offer_deadline_pl()
    new_nda = config.deadlines.nda_deadline_pl() if config.requires_nda else ""

    results: list[dict] = []
    for path in sorted(templates_dir.glob("*.docx")):
        if path.name.startswith("~$"):
            continue

        doc = Document(path)
        expected_row_counts = [len(t.rows) for t in doc.tables]
        changes = 0

        for para in doc.paragraphs:
            new_text, changed = _replace_deadline_text(para.text, new_offer, new_nda)
            if changed:
                para.text = new_text
                changes += 1

        for table in doc.tables:
            for row in table.rows:
                if len(row.cells) < 2:
                    continue
                label = row.cells[0].text.strip().lower()
                if "ofert" in label and new_offer:
                    if row.cells[1].text.strip() != new_offer:
                        row.cells[1].text = new_offer
                        changes += 1
                elif "nda" in label and new_nda:
                    if row.cells[1].text.strip() != new_nda:
                        row.cells[1].text = new_nda
                        changes += 1

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".tmp_{path.stem}_",
            suffix=".docx",
            dir=str(path.parent),
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            doc.save(tmp_path)
            _validate_docx_file(tmp_path, expected_row_counts, config)
            os.replace(tmp_path, path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

        results.append(
            {
                "filename": path.name,
                "changes": changes,
                "table_rows": expected_row_counts,
                "valid": True,
            }
        )

    return results


def _safe_filename_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (value or "firma").strip()).strip("_")
    return cleaned[:48] or "firma"


def generate_eml_draft(
    config: ProjectConfig,
    package_code: str,
    recipient_email: str,
    company_name: str,
    stage: int = 1,
    attachments: list[Path] | None = None,
    output_dir: Path | None = None,
) -> Path:
    pkg = config.find_package(package_code)
    pkg_code = pkg.code if pkg else package_code.strip().upper()
    pkg_name = pkg.name if pkg else pkg_code

    offer_dl = config.deadlines.offer_deadline_pl() or "do ustalenia"
    nda_dl = config.deadlines.nda_deadline_pl() or "do ustalenia"
    signature = (
        config.sender_signature.strip()
        or config.sender_name.strip()
        or "Zespół Ofertowania"
    )

    if config.requires_nda and stage == 1:
        subject = f"[{pkg_code}] Zaproszenie do ofertowania (Etap 1 – NDA) – {pkg_name}"
        body = (
            f"Dzień dobry,\n\n"
            f"zapraszamy firmę {company_name} do udziału w zapytaniu ofertowym "
            f"dla pakietu [{pkg_code}] {pkg_name}.\n\n"
            f"Z uwagi na wymóg poufności w pierwszym etapie prosimy o podpisanie "
            f"i odesłanie załączonego oświadczenia NDA.\n"
            f"- Termin zwrotu podpisanego NDA: {nda_dl}\n"
            f"- Planowany termin składania ofert: {offer_dl}\n\n"
            f"Po zweryfikowaniu NDA przekażemy pełną dokumentację techniczną.\n\n"
            f"Z poważaniem,\n{signature}\n"
        )
    elif config.requires_nda and stage == 2:
        subject = f"[{pkg_code}] Dokumentacja przetargowa (Etap 2) – {config.project_name}"
        subfolders_txt = (
            "\n".join(f"  - {folder}" for folder in pkg.doc_subfolders)
            if pkg and pkg.doc_subfolders
            else "  - Katalog główny pakietu"
        )
        link_txt = pkg.docs_url if pkg and pkg.docs_url else "(do uzupełnienia link)"
        body = (
            f"Dzień dobry,\n\n"
            f"dziękujemy za podpisanie NDA dla projektu {config.project_name} "
            f"(pakiet [{pkg_code}] {pkg_name}).\n\n"
            f"Poniżej przekazujemy dostęp do dokumentacji technicznej:\n"
            f"Link: {link_txt}\n"
            f"Zakres folderów dla pakietu:\n{subfolders_txt}\n\n"
            f"Prosimy o zachowanie poufności przekazanych materiałów oraz złożenie oferty "
            f"w terminie do: {offer_dl}.\n\n"
            f"Z poważaniem,\n{signature}\n"
        )
    else:
        subject = f"[{pkg_code}] Zapytanie ofertowe – {pkg_name} | {config.project_name}"
        subfolders_txt = (
            "\n".join(f"  - {folder}" for folder in pkg.doc_subfolders)
            if pkg and pkg.doc_subfolders
            else ""
        )
        link_section = f"\nLink do dokumentacji: {pkg.docs_url}\n" if pkg and pkg.docs_url else ""
        folders_section = f"Podfoldery pakietu:\n{subfolders_txt}\n" if subfolders_txt else ""
        body = (
            f"Dzień dobry,\n\n"
            f"zapraszamy firmę {company_name} do złożenia oferty podwykonawczej "
            f"w projekcie {config.project_name} dla pakietu [{pkg_code}] {pkg_name}.\n"
            f"{link_section}"
            f"{folders_section}\n"
            f"Termin składania ofert: {offer_dl}\n\n"
            f"Z poważaniem,\n{signature}\n"
        )

    msg = EmailMessage()
    msg["X-Unsent"] = "1"
    if config.sender_email:
        msg["From"] = (
            f"{config.sender_name} <{config.sender_email}>"
            if config.sender_name
            else config.sender_email
        )
    msg["To"] = recipient_email.strip()
    msg["Subject"] = subject
    msg.set_content(body, subtype="plain", charset="utf-8")

    for att_path in attachments or []:
        if att_path.is_file():
            msg.add_attachment(
                att_path.read_bytes(),
                maintype="application",
                subtype="octet-stream",
                filename=att_path.name,
            )

    target_dir = output_dir or Path.cwd()
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_company = _safe_filename_part(company_name)
    out_file = target_dir / f"Etap{stage}_{pkg_code}_{safe_company}.eml"
    out_file.write_bytes(msg.as_bytes())
    return out_file
