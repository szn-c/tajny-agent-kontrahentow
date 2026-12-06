"""Tests for isolated NIP/KRS registry verification client (VAT MF + KRS Open API)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from tak.core.registry_client import (
    InvalidIdentifierError,
    RegistryClient,
    RegistryRateLimitError,
    RegistryUnavailableError,
    normalize_and_validate_krs,
    normalize_and_validate_nip,
)


def _sample_vat_payload(nip: str = "5252344078", krs: str = "0000006865") -> dict:
    return {
        "result": {
            "requestId": "req-mf-12345",
            "requestDateTime": "06-12-2026 12:00:00",
            "subject": {
                "name": "BUDPOL KONSTRUKCJE SP. Z O.O.",
                "nip": nip,
                "statusVat": "Czynny",
                "regon": "012345678",
                "krs": krs,
                "workingAddress": "UL. BUDOWLANA 10, 00-100 WARSZAWA",
                "representatives": [{"firstName": "Jan", "lastName": "Kowalski"}],
                "authorizedClerks": [{"firstName": "Anna", "lastName": "Nowak"}],
                "partners": [],
            },
        }
    }


def _sample_krs_payload(nip: str = "5252344078", with_likwidacja: bool = False) -> dict:
    return {
        "odpis": {
            "rodzaj": "Aktualny",
            "dane": {
                "dzial1": {
                    "danePodmiotu": {
                        "nazwa": "BUDPOL KONSTRUKCJE SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ",
                        "formaPrawna": "SPÓŁKA Z OGRANICZONĄ ODPOWIEDZIALNOŚCIĄ",
                        "identyfikatory": {"nip": nip, "regon": "012345678"},
                    },
                    "siedzibaIAdres": {
                        "siedziba": {"wojewodztwo": "MAZOWIECKIE", "miejscowosc": "WARSZAWA"},
                        "adres": {
                            "ulica": "UL. BUDOWLANA",
                            "nrDomu": "10",
                            "kodPocztowy": "00-100",
                            "miejscowosc": "WARSZAWA",
                        },
                    },
                    "kapital": {
                        "wysokoscKapitaluZakladowego": {"wartosc": "500000,00", "waluta": "PLN"}
                    },
                },
                "dzial2": {
                    "reprezentacja": {
                        "nazwaOrganu": "ZARZĄD",
                        "sposobReprezentacji": (
                            "DO SKŁADANIA OŚWIADCZEŃ W IMIENIU SPÓŁKI WYMAGANE JEST "
                            "WSPÓŁDZIAŁANIE DWÓCH CZŁONKÓW ZARZĄDU."
                        ),
                        "sklad": [
                            {
                                "nazwisko": {"nazwiskoICzlon": "K*******"},
                                "imiona": {"imie": "J**"},
                                "funkcjaWOrganie": "PREZES ZARZĄDU",
                            }
                        ],
                    }
                },
                "dzial3": {
                    "przedmiotDzialalnosci": {
                        "przedmiotPrzewazajacejDzialalnosci": [
                            {
                                "kodDzial": "41",
                                "kodKlasa": "20",
                                "kodPodklasa": "Z",
                                "opis": "ROBOTY BUDOWLANE ZWIĄZANE ZE WZNOSZENIEM BUDYNKÓW",
                            }
                        ]
                    }
                },
                "dzial6": {"likwidacja": {"data": "2026-01-01"}} if with_likwidacja else {},
            },
        }
    }


def test_nip_and_krs_validators() -> None:
    assert normalize_and_validate_nip("PL 525-234-40-78") == "5252344078"
    assert normalize_and_validate_krs("6865") == "0000006865"

    with pytest.raises(InvalidIdentifierError):
        normalize_and_validate_nip("5252344079")
    with pytest.raises(InvalidIdentifierError):
        normalize_and_validate_nip("123")
    with pytest.raises(InvalidIdentifierError):
        normalize_and_validate_krs("0000000000")


def test_verify_company_chains_vat_and_krs_and_uses_24h_cache(tmp_app_root: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "wykazpodatnikowvat.mf.gov.pl":
            assert request.url.path == "/api/search/nip/5252344078"
            return httpx.Response(200, json=_sample_vat_payload())
        if request.url.host == "api-krs.ms.gov.pl":
            assert "/api/krs/OdpisAktualny/0000006865" in request.url.path
            return httpx.Response(200, json=_sample_krs_payload())
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = RegistryClient(db_path=tmp_app_root / "data" / "tak.db", http_client=http)

    profile1 = client.verify_company(nip="525-234-40-78")
    assert profile1.from_cache is False
    assert profile1.vat_status == "Czynny"
    assert profile1.vat_request_id == "req-mf-12345"
    assert profile1.krs == "0000006865"
    assert "WSPÓŁDZIAŁANIE DWÓCH CZŁONKÓW ZARZĄDU" in profile1.representation_rule
    assert profile1.pkd_codes[0]["code"] == "41.20.Z"
    assert profile1.vat_representatives[0]["name"] == "Jan Kowalski"
    assert len(calls) == 2

    # Second call uses SQLite cache (0 extra HTTP calls)
    profile2 = client.verify_company(nip="5252344078")
    assert profile2.from_cache is True
    assert len(calls) == 2


def test_krs_fallback_to_registry_s_and_error_handling(tmp_app_root: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "rejestr=P" in str(request.url):
            return httpx.Response(404)
        if "rejestr=S" in str(request.url):
            return httpx.Response(200, json=_sample_krs_payload(with_likwidacja=True))
        if "5261040828" in str(request.url):
            return httpx.Response(400, json={"code": "WL-191", "message": "Limit wyczerpany"})
        if "5252344078" in str(request.url):
            return httpx.Response(503, text="<html>Service Unavailable</html>")
        return httpx.Response(
            200, content=json.dumps({"result": {"requestId": "x", "subject": None}})
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = RegistryClient(db_path=tmp_app_root / "data" / "tak.db", http_client=http)

    krs_res = client.lookup_krs("6865")
    assert krs_res["found"] is True
    prof = client.verify_company(krs="6865")
    assert "UWAGA" in prof.krs_status
    assert prof.krs_warnings

    with pytest.raises(RegistryRateLimitError):
        client.lookup_vat_by_nip("5261040828")

    with pytest.raises(RegistryUnavailableError):
        client.lookup_vat_by_nip("5252344078")
