"""Atomic Excel Rejestr_RFQ.xlsx generator, updater, lock checker, and release-check validator."""

from __future__ import annotations

import os
import re
import tempfile
import zipfile
from copy import copy
from dataclasses import dataclass
from pathlib import Path

from lxml import etree
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from tak.config import ProjectConfig


class RegistryLockedError(Exception):
    """Raised when the Excel file is locked by an open Excel instance (~$ lockfile)."""


class RegistryIntegrityError(Exception):
    """Raised when generated/modified .xlsx fails ZIP/XML/formula release-check."""


KONTROLA_SHEET = "Kontrola_Zapytan"
PODSUMOWANIE_SHEET = "Podsumowanie_Branzowe"
CENY_SHEET = "Ceny_Jednostkowe"

KONTROLA_HEADERS = [
    "Pakiet",
    "Branża",
    "Firma",
    "NIP",
    "E-mail",
    "Data wysyłki",
    "Etap",
    "Status audytu",
    "Status NDA",
    "Oferta złożona",
    "Kwota netto [PLN]",
    "Uwagi",
]

KONTROLA_WIDTHS = [12, 28, 30, 14, 28, 16, 8, 15, 14, 15, 18, 34]

_HEADER_FILL = PatternFill("solid", fgColor="1E293B")
_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_TITLE_FILL = PatternFill("solid", fgColor="0F172A")
_TITLE_FONT = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
_TOTAL_FILL = PatternFill("solid", fgColor="E2E8F0")
_BODY_FONT = Font(name="Calibri", size=10, color="0F172A")
_BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="0F172A")
_THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)

_EXCEL_ERRORS = {"#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!"}


@dataclass
class RfqRegistryRow:
    package_code: str
    trade_name: str
    company_name: str
    nip: str = ""
    email: str = ""
    sent_at: str = ""
    stage: int = 1
    audit_status: str = "PASS"
    nda_status: str = "N/D"
    offer_received: str = "NIE"
    offer_amount_pln: float | None = None
    notes: str = ""


def assert_not_locked(path: Path) -> None:
    lock_file = path.parent / f"~${path.name}"
    if lock_file.exists():
        raise RegistryLockedError(
            f"Plik '{path.name}' jest aktualnie otwarty w programie Excel "
            f"(wykryto plik blokady '{lock_file.name}'). Zamknij Excel i spróbuj ponownie."
        )


def _style_header_row(ws, row_idx: int, col_count: int) -> None:
    ws.row_dimensions[row_idx].height = 24
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        cell.border = _THIN_BORDER


def _copy_row_values_and_styles(ws, src_row: int, dst_row: int, max_col: int) -> None:
    for col in range(1, max_col + 1):
        src = ws.cell(row=src_row, column=col)
        dst = ws.cell(row=dst_row, column=col)
        dst.value = src.value
        if src.has_style:
            dst.font = copy(src.font)
            dst.fill = copy(src.fill)
            dst.border = copy(src.border)
            dst.alignment = copy(src.alignment)
            dst.number_format = src.number_format


def _write_kontrola_row(ws, row_idx: int, row: RfqRegistryRow) -> None:
    values = [
        row.package_code.strip().upper(),
        row.trade_name.strip(),
        row.company_name.strip(),
        row.nip.strip(),
        row.email.strip(),
        row.sent_at.strip(),
        int(row.stage),
        row.audit_status.strip().upper(),
        row.nda_status.strip().upper(),
        row.offer_received.strip().upper(),
        row.offer_amount_pln,
        row.notes.strip(),
    ]
    ws.row_dimensions[row_idx].height = 20
    for col_idx, val in enumerate(values, start=1):
        cell = ws.cell(row=row_idx, column=col_idx, value=val)
        cell.font = _BODY_FONT
        cell.border = _THIN_BORDER
        if col_idx == 7:
            cell.alignment = Alignment(horizontal="center", vertical="center")
        elif col_idx == 11:
            cell.alignment = Alignment(horizontal="right", vertical="center")
            cell.number_format = "#,##0.00"
        else:
            cell.alignment = Alignment(horizontal="left", vertical="center")


def _update_filter_metadata(wb: Workbook, ws) -> None:
    last_row = max(ws.max_row, 2)
    ws.auto_filter.ref = f"A2:L{last_row}"
    wb.defined_names.pop("_xlnm._FilterDatabase", None)
    ws.defined_names.pop("_xlnm._FilterDatabase", None)


def _sync_podsumowanie_sheet(wb: Workbook, packages: list[tuple[str, str]]) -> None:
    ws = wb[PODSUMOWANIE_SHEET]
    existing_codes: dict[str, int] = {}
    total_row = None

    for r in range(3, ws.max_row + 1):
        val = ws.cell(row=r, column=1).value
        if val is None:
            continue
        code = str(val).strip()
        if code.upper() == "SUMA":
            total_row = r
            break
        if code:
            existing_codes[code.upper()] = r

    if total_row is None:
        total_row = max(ws.max_row + 1, 3)

    for code, name in packages:
        code_upper = code.strip().upper()
        if not code_upper or code_upper in existing_codes:
            continue
        # Shift total row down by 1
        _copy_row_values_and_styles(ws, total_row, total_row + 1, 6)
        r = total_row
        total_row += 1
        ws.cell(row=r, column=1, value=code_upper).font = _BOLD_FONT
        ws.cell(row=r, column=2, value=name).font = _BODY_FONT
        ws.cell(row=r, column=3, value=f"=COUNTIF({KONTROLA_SHEET}!$A$3:$A$5000, A{r})")
        ws.cell(
            row=r,
            column=4,
            value=(
                f"=COUNTIFS({KONTROLA_SHEET}!$A$3:$A$5000, A{r}, "
                f'{KONTROLA_SHEET}!$I$3:$I$5000, "PASS")'
            ),
        )
        ws.cell(
            row=r,
            column=5,
            value=(
                f"=COUNTIFS({KONTROLA_SHEET}!$A$3:$A$5000, A{r}, "
                f'{KONTROLA_SHEET}!$J$3:$J$5000, "TAK")'
            ),
        )
        c_sum = ws.cell(
            row=r,
            column=6,
            value=f"=SUMIFS({KONTROLA_SHEET}!$K$3:$K$5000, {KONTROLA_SHEET}!$A$3:$A$5000, A{r})",
        )
        c_sum.number_format = "#,##0.00"
        for col in range(1, 7):
            ws.cell(row=r, column=col).border = _THIN_BORDER
            ws.cell(row=r, column=col).fill = PatternFill(fill_type=None)
            if col >= 3:
                ws.cell(row=r, column=col).font = _BODY_FONT
        existing_codes[code_upper] = r

    last_pkg_row = total_row - 1
    ws.cell(row=total_row, column=1, value="SUMA").font = _BOLD_FONT
    ws.cell(row=total_row, column=2, value="Razem projekt").font = _BOLD_FONT
    for col, col_letter in ((3, "C"), (4, "D"), (5, "E"), (6, "F")):
        cell = ws.cell(row=total_row, column=col)
        if last_pkg_row >= 3:
            cell.value = f"=SUM({col_letter}3:{col_letter}{last_pkg_row})"
        else:
            cell.value = 0
        cell.font = _BOLD_FONT
        if col == 6:
            cell.number_format = "#,##0.00"
    for col in range(1, 7):
        c = ws.cell(row=total_row, column=col)
        c.fill = _TOTAL_FILL
        c.border = _THIN_BORDER


def _atomic_save_and_verify(wb: Workbook, target_path: Path) -> dict:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".tmp_{target_path.stem}_",
        suffix=".xlsx",
        dir=str(target_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        wb.save(tmp_path)
        wb.close()
        report = release_check(tmp_path)
        os.replace(tmp_path, target_path)
        return report
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def create_registry_template(path: Path, config: ProjectConfig) -> Path:
    assert_not_locked(path)

    wb = Workbook()

    # Sheet 1: Kontrola_Zapytan
    ws_main = wb.active
    ws_main.title = KONTROLA_SHEET
    ws_main.merge_cells("A1:L1")
    mode_label = "TRYB NDA (2-etapowy)" if config.requires_nda else "TRYB STANDARDOWY (bez NDA)"
    title_cell = ws_main["A1"]
    title_cell.value = f"TAK – Rejestr Zapytań Ofertowych | {config.project_code} | {mode_label}"
    title_cell.fill = _TITLE_FILL
    title_cell.font = _TITLE_FONT
    title_cell.alignment = Alignment(horizontal="left", vertical="center")
    ws_main.row_dimensions[1].height = 28

    for idx, (header, width) in enumerate(
        zip(KONTROLA_HEADERS, KONTROLA_WIDTHS, strict=True), start=1
    ):
        ws_main.cell(row=2, column=idx, value=header)
        ws_main.column_dimensions[get_column_letter(idx)].width = width
    _style_header_row(ws_main, 2, len(KONTROLA_HEADERS))
    ws_main.freeze_panes = "A3"

    # Sheet 2: Podsumowanie_Branzowe
    ws_sum = wb.create_sheet(title=PODSUMOWANIE_SHEET)
    ws_sum.merge_cells("A1:F1")
    sum_title = ws_sum["A1"]
    sum_title.value = f"Podsumowanie Branżowe | {config.project_code}"
    sum_title.fill = _TITLE_FILL
    sum_title.font = _TITLE_FONT
    sum_title.alignment = Alignment(horizontal="left", vertical="center")
    ws_sum.row_dimensions[1].height = 28

    sum_headers = [
        ("Kod pakietu", 14),
        ("Nazwa branży", 32),
        ("Wysłane zapytania", 18),
        ("NDA PASS", 14),
        ("Złożone oferty", 16),
        ("Suma ofert netto [PLN]", 22),
    ]
    for idx, (hdr, width) in enumerate(sum_headers, start=1):
        ws_sum.cell(row=2, column=idx, value=hdr)
        ws_sum.column_dimensions[get_column_letter(idx)].width = width
    _style_header_row(ws_sum, 2, len(sum_headers))
    ws_sum.freeze_panes = "A3"

    ws_sum.cell(row=3, column=1, value="SUMA")
    _sync_podsumowanie_sheet(wb, [(p.code, p.name) for p in config.packages])

    # Sheet 3: Ceny_Jednostkowe
    ws_prices = wb.create_sheet(title=CENY_SHEET)
    ws_prices.merge_cells("A1:H1")
    pr_title = ws_prices["A1"]
    pr_title.value = f"Zestawienie Cen Jednostkowych | {config.project_code}"
    pr_title.fill = _TITLE_FILL
    pr_title.font = _TITLE_FONT
    pr_title.alignment = Alignment(horizontal="left", vertical="center")
    ws_prices.row_dimensions[1].height = 28

    price_headers = [
        ("Pakiet", 12),
        ("Firma", 28),
        ("Pozycja / Roboty", 34),
        ("J.m.", 10),
        ("Ilość", 12),
        ("Cena jedn. netto [PLN]", 22),
        ("Wartość netto [PLN]", 20),
        ("Wyłączenia / Uwagi", 36),
    ]
    for idx, (hdr, width) in enumerate(price_headers, start=1):
        ws_prices.cell(row=2, column=idx, value=hdr)
        ws_prices.column_dimensions[get_column_letter(idx)].width = width
    _style_header_row(ws_prices, 2, len(price_headers))
    ws_prices.freeze_panes = "A3"

    _update_filter_metadata(wb, ws_main)
    _atomic_save_and_verify(wb, path)
    return path


def upsert_rfq_rows(
    path: Path,
    rows: list[RfqRegistryRow],
    config: ProjectConfig | None = None,
) -> dict:
    assert_not_locked(path)

    if not path.exists():
        if config is None:
            raise FileNotFoundError(f"Brak pliku rejestru: {path}")
        create_registry_template(path, config)

    wb = load_workbook(path)
    if KONTROLA_SHEET not in wb.sheetnames:
        wb.close()
        raise RegistryIntegrityError(f"Brak wymaganego arkusza '{KONTROLA_SHEET}'.")

    ws = wb[KONTROLA_SHEET]
    max_col = len(KONTROLA_HEADERS)

    for entry in rows:
        pkg = entry.package_code.strip().upper()
        email_key = entry.email.strip().lower()
        company_key = entry.company_name.strip().lower()

        # Find existing row match
        matched_row = None
        last_pkg_row = None
        last_data_row = 2

        for r in range(3, ws.max_row + 1):
            c_pkg = ws.cell(row=r, column=1).value
            c_comp = ws.cell(row=r, column=3).value
            c_email = ws.cell(row=r, column=5).value
            if c_pkg is None and c_comp is None and c_email is None:
                continue
            last_data_row = r
            row_pkg = str(c_pkg or "").strip().upper()
            row_comp = str(c_comp or "").strip().lower()
            row_email = str(c_email or "").strip().lower()

            if row_pkg == pkg:
                last_pkg_row = r
                if email_key and row_email == email_key:
                    matched_row = r
                    break
                if not email_key and company_key and row_comp == company_key:
                    matched_row = r
                    break

        if matched_row is not None:
            _write_kontrola_row(ws, matched_row, entry)
        elif last_pkg_row is not None and last_pkg_row < last_data_row:
            insert_at = last_pkg_row + 1
            for r in range(last_data_row, insert_at - 1, -1):
                _copy_row_values_and_styles(ws, r, r + 1, max_col)
            _write_kontrola_row(ws, insert_at, entry)
        else:
            append_at = last_data_row + 1
            _write_kontrola_row(ws, append_at, entry)

    _update_filter_metadata(wb, ws)
    if PODSUMOWANIE_SHEET in wb.sheetnames:
        pkgs_seen = [(r.package_code, r.trade_name or r.package_code) for r in rows]
        _sync_podsumowanie_sheet(wb, pkgs_seen)

    return _atomic_save_and_verify(wb, path)


def read_registry_rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if KONTROLA_SHEET not in wb.sheetnames:
            return []
        ws = wb[KONTROLA_SHEET]
        results: list[dict] = []
        for idx, row in enumerate(ws.iter_rows(min_row=3, max_col=12, values_only=True), start=3):
            if not any(cell is not None and str(cell).strip() != "" for cell in row):
                continue
            results.append(
                {
                    "row_number": idx,
                    "package_code": str(row[0] or ""),
                    "trade_name": str(row[1] or ""),
                    "company_name": str(row[2] or ""),
                    "nip": str(row[3] or ""),
                    "email": str(row[4] or ""),
                    "sent_at": str(row[5] or ""),
                    "stage": int(row[6]) if row[6] is not None else 1,
                    "audit_status": str(row[7] or ""),
                    "nda_status": str(row[8] or ""),
                    "offer_received": str(row[9] or "NIE"),
                    "offer_amount_pln": float(row[10]) if row[10] is not None else None,
                    "notes": str(row[11] or ""),
                }
            )
        return results
    finally:
        wb.close()


def release_check(path: Path) -> dict:
    if not path.is_file():
        raise RegistryIntegrityError(f"Brak pliku do walidacji: {path}")

    # 1 & 2. ZIP integrity + XML parsing via lxml
    try:
        with zipfile.ZipFile(path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RegistryIntegrityError(f"Uszkodzony wpis ZIP w .xlsx: {bad}")
            for name in zf.namelist():
                if name.endswith((".xml", ".rels")):
                    raw_xml = zf.read(name)
                    try:
                        etree.fromstring(raw_xml)
                    except etree.XMLSyntaxError as exc:
                        raise RegistryIntegrityError(
                            f"Błąd składni XML w '{name}': {exc}"
                        ) from exc
    except zipfile.BadZipFile as exc:
        raise RegistryIntegrityError(f"Nieprawidłowy kontener ZIP .xlsx: {exc}") from exc

    # 3, 4, 5. Workbook structure, filters, and formula checks
    wb = load_workbook(path, data_only=False)
    try:
        for req_sheet in (KONTROLA_SHEET, PODSUMOWANIE_SHEET, CENY_SHEET):
            if req_sheet not in wb.sheetnames:
                raise RegistryIntegrityError(f"Brak wymaganego arkusza: {req_sheet}")

        ws_main = wb[KONTROLA_SHEET]
        expected_last_row = max(ws_main.max_row, 2)
        expected_ref = f"A2:L{expected_last_row}"
        if ws_main.auto_filter.ref != expected_ref:
            raise RegistryIntegrityError(
                f"Nieaktualny zakres autoFilter: '{ws_main.auto_filter.ref}' != '{expected_ref}'"
            )

        expected_attr = f"'{KONTROLA_SHEET}'!$A$2:$L${expected_last_row}"
        with zipfile.ZipFile(path, "r") as zf:
            wb_root = etree.fromstring(zf.read("xl/workbook.xml"))
        ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        filter_nodes = wb_root.xpath(
            ".//main:definedName[@name='_xlnm._FilterDatabase']", namespaces=ns
        )
        if not filter_nodes:
            raise RegistryIntegrityError("Brak nazwy zdefiniowanej _xlnm._FilterDatabase.")
        actual_attr = (filter_nodes[0].text or "").strip()
        if actual_attr != expected_attr:
            raise RegistryIntegrityError(
                f"Nieaktualny zakres _xlnm._FilterDatabase: "
                f"'{actual_attr}' != '{expected_attr}'"
            )

        row_count = 0
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                if sheet_name == KONTROLA_SHEET and r_idx >= 3 and any(v is not None for v in row):
                    row_count += 1
                for val in row:
                    if isinstance(val, str):
                        if any(err in val for err in _EXCEL_ERRORS):
                            raise RegistryIntegrityError(
                                f"Wykryto błąd formuły w '{sheet_name}' (wiersz {r_idx}): {val}"
                            )
                        if re.search(r"_xlfn\.", val, re.IGNORECASE):
                            raise RegistryIntegrityError(
                                f"Wykryto nieprzenośną formułę _xlfn. w '{sheet_name}': {val}"
                            )

        return {
            "ok": True,
            "row_count": row_count,
            "sheets": list(wb.sheetnames),
            "auto_filter": ws_main.auto_filter.ref,
        }
    finally:
        wb.close()
