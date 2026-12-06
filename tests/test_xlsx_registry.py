"""Tests for atomic Rejestr_RFQ.xlsx generation, package shifting, and release-check."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from lxml import etree
from openpyxl import load_workbook

from tak.config import ProjectConfig
from tak.core.xlsx_registry import (
    KONTROLA_SHEET,
    PODSUMOWANIE_SHEET,
    RegistryLockedError,
    RfqRegistryRow,
    create_registry_template,
    read_registry_rows,
    release_check,
    upsert_rfq_rows,
)


def test_create_template_and_upsert_shifts_packages_cleanly(
    tmp_path: Path, sample_non_nda_config: ProjectConfig
) -> None:
    xlsx_path = tmp_path / "Rejestr_RFQ.xlsx"
    create_registry_template(xlsx_path, sample_non_nda_config)
    check0 = release_check(xlsx_path)
    assert check0["ok"] is True
    assert check0["row_count"] == 0

    # Insert 1 KON-01 row and 1 SAN-01 row
    upsert_rfq_rows(
        xlsx_path,
        [
            RfqRegistryRow(
                package_code="KON-01",
                trade_name="Konstrukcja żelbetowa",
                company_name="BetonPol Sp. z o.o.",
                nip="5252344078",
                email="oferty@betonpol.pl",
                sent_at="2026-12-06",
                stage=1,
                audit_status="PASS",
            ),
            RfqRegistryRow(
                package_code="SAN-01",
                trade_name="Instalacje sanitarne",
                company_name="HydroTech S.A.",
                nip="1130000001",
                email="biuro@hydrotech.pl",
                sent_at="2026-12-06",
                stage=1,
                audit_status="PASS",
            ),
        ],
        config=sample_non_nda_config,
    )

    # Insert another KON-01 row -> must group under KON-01 and shift SAN-01 down!
    upsert_rfq_rows(
        xlsx_path,
        [
            RfqRegistryRow(
                package_code="KON-01",
                trade_name="Konstrukcja żelbetowa",
                company_name="ŻelbetBud Sp. z o.o.",
                email="wyceny@zelbetbud.pl",
                sent_at="2026-12-06",
                stage=1,
                audit_status="PASS",
                offer_received="TAK",
                offer_amount_pln=150000.0,
            )
        ],
        config=sample_non_nda_config,
    )

    # Update existing KON-01 row by email
    report = upsert_rfq_rows(
        xlsx_path,
        [
            RfqRegistryRow(
                package_code="KON-01",
                trade_name="Konstrukcja żelbetowa",
                company_name="BetonPol Sp. z o.o.",
                nip="5252344078",
                email="oferty@betonpol.pl",
                sent_at="2026-12-06",
                stage=2,
                audit_status="PASS",
                nda_status="PASS",
            )
        ],
    )
    assert report["ok"] is True
    assert report["row_count"] == 3

    rows = read_registry_rows(xlsx_path)
    assert [r["package_code"] for r in rows] == ["KON-01", "KON-01", "SAN-01"]
    assert rows[0]["nda_status"] == "PASS"
    assert rows[1]["offer_amount_pln"] == 150000.0

    wb = load_workbook(xlsx_path, data_only=False)
    try:
        ws = wb[KONTROLA_SHEET]
        assert ws.auto_filter.ref == "A2:L5"
        ws_sum = wb[PODSUMOWANIE_SHEET]
        assert "COUNTIF" in str(ws_sum["C3"].value)
        assert ws_sum["A5"].value == "SUMA"
    finally:
        wb.close()

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        wb_xml = etree.fromstring(zf.read("xl/workbook.xml"))
    dn = wb_xml.xpath(
        ".//m:definedName[@name='_xlnm._FilterDatabase']",
        namespaces={"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"},
    )
    assert len(dn) == 1
    assert dn[0].text == "'Kontrola_Zapytan'!$A$2:$L$5"


def test_lockfile_blocks_write(tmp_path: Path, sample_non_nda_config: ProjectConfig) -> None:
    xlsx_path = tmp_path / "Rejestr_RFQ.xlsx"
    create_registry_template(xlsx_path, sample_non_nda_config)
    lock_path = tmp_path / "~$Rejestr_RFQ.xlsx"
    lock_path.write_text("locked", encoding="utf-8")

    with pytest.raises(RegistryLockedError):
        upsert_rfq_rows(
            xlsx_path,
            [
                RfqRegistryRow(
                    package_code="KON-01",
                    trade_name="Konstrukcja",
                    company_name="Test",
                    email="a@test.pl",
                )
            ],
        )
