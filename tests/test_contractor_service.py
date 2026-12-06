"""Tests for ContractorService CRUD, search filters, CSV/XLSX import, quarantine, and history."""

from __future__ import annotations

import io
from pathlib import Path

from openpyxl import Workbook

from tak.core.contractor_service import ContractorService
from tak.core.registry_client import CompanyRegistryProfile


def test_contractor_crud_search_and_history_metrics(tmp_app_root: Path) -> None:
    svc = ContractorService(tmp_app_root / "data" / "tak.db")

    c1 = svc.create_contractor(
        {
            "name": "BetonPol Sp. z o.o.",
            "nip": "5252344078",
            "voivodeship": "mazowieckie",
            "city": "Warszawa",
            "rating": 5,
            "status": "active",
            "trades": [{"trade_code": "KON-01", "scope_tags": "żelbet, płyty fundamentowe"}],
            "contacts": [
                {"full_name": "Jan Nowak", "email": "jan@betonpol.pl", "is_primary": True}
            ],
        }
    )
    c2 = svc.create_contractor(
        {
            "name": "StalBud S.A.",
            "nip": "5261040828",
            "voivodeship": "śląskie",
            "city": "Katowice",
            "rating": 3,
            "status": "quarantine",
            "trades": [{"trade_code": "STA-01", "scope_tags": "hale stalowe"}],
        }
    )

    # Search active by trade & scope tag
    found = svc.search_contractors(query="płyty", trade_code="KON-01", min_rating=4)
    assert len(found) == 1
    assert found[0]["id"] == c1["id"]

    # Quarantine listing and promotion
    quar = svc.search_contractors(status="quarantine")
    assert len(quar) == 1
    promoted = svc.promote_from_quarantine(c2["id"])
    assert promoted["status"] == "active"

    # Record RFQ interaction and update offer
    hid = svc.record_rfq_interaction(
        project_code="PRJ-STD-01",
        package_code="KON-01",
        company_name="BetonPol Sp. z o.o.",
        email_sent_to="jan@betonpol.pl",
        sent_at="2026-12-06",
        audit_status="PASS",
    )
    svc.update_rfq_interaction(hid, offer_received=True, offer_amount_pln=245000.0)

    reloaded = svc.get_contractor(c1["id"])
    assert reloaded["rfq_count"] == 1
    assert reloaded["offer_count"] == 1
    assert len(svc.search_contractors(only_with_offers=True)) == 1


def test_import_csv_and_xlsx_deduplicates(tmp_app_root: Path) -> None:
    svc = ContractorService(tmp_app_root / "data" / "tak.db")

    csv_data = (
        "Nazwa;NIP;Branża;Zakres;Województwo;Miasto;E-mail\n"
        "BetonPol;5252344078;KON-01;stropy monolityczne;mazowieckie;Warszawa;a@betonpol.pl\n"
        "ElektroMax;;ELK-01;rozdzielnice SN;małopolskie;Kraków;b@elektromax.pl\n"
    ).encode()
    res_csv = svc.import_contractors_from_table(csv_data, "firmy.csv", default_status="quarantine")
    assert res_csv["inserted"] == 2
    assert res_csv["updated"] == 0

    wb = Workbook()
    ws = wb.active
    ws.append(["Nazwa", "NIP", "Branża", "Miasto", "E-mail"])
    ws.append(["BetonPol Sp. z o.o.", "5252344078", "KON-01", "Warszawa", "nowy@betonpol.pl"])
    buf = io.BytesIO()
    wb.save(buf)

    res_xlsx = svc.import_contractors_from_table(buf.getvalue(), "firmy.xlsx")
    assert res_xlsx["updated"] == 1
    assert res_xlsx["inserted"] == 0


def test_upsert_from_registry_and_anonymous_queries(tmp_app_root: Path) -> None:
    svc = ContractorService(tmp_app_root / "data" / "tak.db")
    profile = CompanyRegistryProfile(
        nip="5252344078",
        krs="0000006865",
        name="BUDPOL SP. Z O.O.",
        vat_status="Czynny",
        krs_status="AKTYWNA",
        representation_rule="Zarząd dwuosobowy",
        checked_at="2026-12-06T10:00:00+00:00",
    )
    saved = svc.upsert_from_registry(
        profile,
        trades=[{"trade_code": "KON-01", "scope_tags": "żelbet"}],
    )
    assert saved["krs"] == "0000006865"
    assert saved["vat_status"] == "Czynny"

    exported = svc.export_contractors_csv([saved])
    assert "BUDPOL SP. Z O.O." in exported

    gen = svc.generate_anonymous_search_queries(
        trade_name="Konstrukcja żelbetowa",
        scope="płyta fundamentowa",
        voivodeship="małopolskie",
        city="Kraków",
    )
    assert len(gen["queries"]) == 3
    assert "Kraków" in gen["llm_prompt"]
