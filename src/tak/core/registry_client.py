"""Isolated Polish public registry client (Biała Lista VAT MF + Otwarte API KRS).

Security boundary: functions in this module accept ONLY validated NIP or KRS numbers.
No project names, tender terms, or confidential data may ever enter this module.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from tak.db import get_connection, init_db

VAT_API_BASE = "https://wykazpodatnikowvat.mf.gov.pl"
KRS_API_BASE = "https://api-krs.ms.gov.pl"
EKRS_SEARCH_URL = "https://wyszukiwarka-krs.ms.gov.pl/"


class InvalidIdentifierError(ValueError):
    """Raised when a NIP or KRS number fails format or checksum validation."""


class RegistryRateLimitError(RuntimeError):
    """Raised when a public registry returns HTTP 429 or daily limit WL-191."""


class RegistryUnavailableError(RuntimeError):
    """Raised when a public registry returns HTTP 5xx or network error."""


def normalize_and_validate_nip(nip: str) -> str:
    cleaned = re.sub(r"[\s\-]+", "", (nip or "").strip()).upper()
    if cleaned.startswith("PL"):
        cleaned = cleaned[2:]
    if not re.fullmatch(r"\d{10}", cleaned):
        raise InvalidIdentifierError("NIP musi składać się z dokładnie 10 cyfr.")

    weights = (6, 5, 7, 2, 3, 4, 5, 6, 7)
    checksum = sum(int(cleaned[i]) * weights[i] for i in range(9)) % 11
    if checksum == 10 or checksum != int(cleaned[9]):
        raise InvalidIdentifierError(f"Nieprawidłowa suma kontrolna numeru NIP: {cleaned}.")
    return cleaned


def normalize_and_validate_krs(krs: str) -> str:
    cleaned = re.sub(r"[\s\-]+", "", (krs or "").strip()).upper()
    if cleaned.startswith("KRS"):
        cleaned = cleaned[3:]
    if not re.fullmatch(r"\d{1,10}", cleaned) or int(cleaned) == 0:
        raise InvalidIdentifierError("KRS musi zawierać od 1 do 10 cyfr (różnych od zera).")
    return cleaned.zfill(10)


class CompanyRegistryProfile(BaseModel):
    nip: str = ""
    krs: str = ""
    regon: str = ""
    name: str = ""
    legal_form: str = ""
    address: str = ""
    voivodeship: str = ""
    city: str = ""
    vat_status: str = ""
    vat_request_id: str = ""
    krs_status: str = ""
    krs_warnings: list[str] = Field(default_factory=list)
    pkd_codes: list[dict[str, str]] = Field(default_factory=list)
    representation_rule: str = ""
    krs_board_roles: list[dict[str, str]] = Field(default_factory=list)
    vat_representatives: list[dict[str, str]] = Field(default_factory=list)
    share_capital: str = ""
    ekrs_url: str = EKRS_SEARCH_URL
    sources_used: list[str] = Field(default_factory=list)
    from_cache: bool = False
    checked_at: str = ""


def _parse_krs_payload(raw: dict[str, Any]) -> dict[str, Any]:
    odpis = raw.get("odpis") or {}
    dane = odpis.get("dane") or {}
    dzial1 = dane.get("dzial1") or {}
    dzial2 = dane.get("dzial2") or {}
    dzial3 = dane.get("dzial3") or {}
    dzial6 = dane.get("dzial6") or {}

    podmiot = dzial1.get("danePodmiotu") or {}
    ident = podmiot.get("identyfikatory") or {}
    siedziba_adres = dzial1.get("siedzibaIAdres") or {}
    siedziba = siedziba_adres.get("siedziba") or {}
    adres = siedziba_adres.get("adres") or {}

    street = str(adres.get("ulica") or "").strip()
    nr_domu = str(adres.get("nrDomu") or "").strip()
    nr_lokalu = str(adres.get("nrLokalu") or "").strip()
    kod = str(adres.get("kodPocztowy") or "").strip()
    miejscowosc = str(adres.get("miejscowosc") or siedziba.get("miejscowosc") or "").strip()
    woj = str(siedziba.get("wojewodztwo") or "").strip()

    street_part = street
    if nr_domu:
        street_part = f"{street_part} {nr_domu}".strip()
        if nr_lokalu:
            street_part = f"{street_part}/{nr_lokalu}"
    city_part = f"{kod} {miejscowosc}".strip()
    full_address = ", ".join(p for p in (street_part, city_part) if p)

    kapital_info = (dzial1.get("kapital") or {}).get("wysokoscKapitaluZakladowego") or {}
    share_capital = ""
    if kapital_info.get("wartosc"):
        share_capital = f"{kapital_info.get('wartosc')} {kapital_info.get('waluta', 'PLN')}".strip()

    rep = dzial2.get("reprezentacja") or {}
    if isinstance(rep, list):
        rep = rep[0] if rep else {}
    rep_rule = str(rep.get("sposobReprezentacji") or "").strip()
    organ_name = str(rep.get("nazwaOrganu") or "").strip()

    board_roles: list[dict[str, str]] = []
    for member in rep.get("sklad") or []:
        if not isinstance(member, dict):
            continue
        nazwisko_obj = member.get("nazwisko") or {}
        imiona_obj = member.get("imiona") or {}
        surname = (
            nazwisko_obj.get("nazwiskoICzlon")
            if isinstance(nazwisko_obj, dict)
            else str(nazwisko_obj)
        ) or ""
        first_name = (
            imiona_obj.get("imie") if isinstance(imiona_obj, dict) else str(imiona_obj)
        ) or ""
        role = str(member.get("funkcjaWOrganie") or organ_name or "").strip()
        full_display = f"{first_name} {surname}".strip()
        board_roles.append({"name": full_display, "role": role})

    for prok in dzial2.get("prokurenci") or []:
        if not isinstance(prok, dict):
            continue
        nazwisko_obj = prok.get("nazwisko") or {}
        imiona_obj = prok.get("imiona") or {}
        surname = (
            nazwisko_obj.get("nazwiskoICzlon")
            if isinstance(nazwisko_obj, dict)
            else str(nazwisko_obj)
        ) or ""
        first_name = (
            imiona_obj.get("imie") if isinstance(imiona_obj, dict) else str(imiona_obj)
        ) or ""
        kind = str(prok.get("rodzajProkury") or "PROKURENT").strip()
        board_roles.append({"name": f"{first_name} {surname}".strip(), "role": kind})

    pkd_codes: list[dict[str, str]] = []
    pkd_section = dzial3.get("przedmiotDzialalnosci") or {}
    for key in ("przedmiotPrzewazajacejDzialalnosci", "przedmiotPozostalejDzialalnosci"):
        items = pkd_section.get(key) or []
        for item in items:
            if not isinstance(item, dict):
                continue
            d = str(item.get("kodDzial") or "").strip()
            k = str(item.get("kodKlasa") or "").strip()
            p = str(item.get("kodPodklasa") or "").strip()
            code = ".".join(part for part in (d, k, p) if part)
            if code:
                pkd_codes.append({"code": code, "description": str(item.get("opis") or "").strip()})

    warnings: list[str] = []
    if dzial6.get("likwidacja"):
        warnings.append("Wpis w Dziale 6: likwidacja podmiotu")
    if dzial6.get("postepowanieUpadlosciowe"):
        warnings.append("Wpis w Dziale 6: postępowanie upadłościowe")
    if dzial6.get("postepowanieRestrukturyzacyjne"):
        warnings.append("Wpis w Dziale 6: postępowanie restrukturyzacyjne")
    if dzial6.get("postepowanieUkladowe"):
        warnings.append("Wpis w Dziale 6: postępowanie układowe")
    if dzial6.get("rozwiazanieUniewaznienie"):
        warnings.append("Wpis w Dziale 6: rozwiązanie / unieważnienie")

    krs_status = "UWAGA (Dział 6)" if warnings else "AKTYWNA"
    if odpis.get("rodzaj") and "Aktualny" in str(odpis.get("rodzaj")) and not warnings:
        krs_status = "AKTYWNA"

    return {
        "name": str(podmiot.get("nazwa") or "").strip(),
        "legal_form": str(podmiot.get("formaPrawna") or "").strip(),
        "nip": str(ident.get("nip") or "").strip(),
        "regon": str(ident.get("regon") or "").strip(),
        "address": full_address,
        "voivodeship": woj.lower(),
        "city": miejscowosc,
        "share_capital": share_capital,
        "representation_rule": rep_rule,
        "krs_board_roles": board_roles,
        "pkd_codes": pkd_codes,
        "krs_warnings": warnings,
        "krs_status": krs_status,
    }


def _parse_vat_persons(subject: dict[str, Any]) -> list[dict[str, str]]:
    persons: list[dict[str, str]] = []
    role_map = (
        ("representatives", "Reprezentant"),
        ("authorizedClerks", "Prokurent"),
        ("partners", "Wspólnik"),
    )
    for field_name, role_label in role_map:
        for person in subject.get(field_name) or []:
            if not isinstance(person, dict):
                continue
            first = str(person.get("firstName") or "").strip()
            last = str(person.get("lastName") or "").strip()
            company = str(person.get("companyName") or "").strip()
            label = f"{first} {last}".strip() or company
            if label:
                persons.append({"name": label, "role": role_label})
    return persons


class RegistryClient:
    """Client for Biała Lista VAT MF and Otwarte API KRS with SQLite 24h caching."""

    def __init__(
        self,
        db_path: Path | None = None,
        http_client: httpx.Client | None = None,
        cache_ttl_hours: int = 24,
    ) -> None:
        self.db_path = db_path
        self._external_client = http_client
        self.cache_ttl_hours = cache_ttl_hours
        if self.db_path is not None:
            init_db(self.db_path)

    def _get_http(self) -> tuple[httpx.Client, bool]:
        if self._external_client is not None:
            return self._external_client, False
        client = httpx.Client(
            timeout=15.0,
            headers={"Accept": "application/json", "User-Agent": "TAK-RFQ-Desktop/0.1"},
        )
        return client, True

    def _read_cache(
        self, identifier_type: str, identifier: str, source: str
    ) -> tuple[dict[str, Any], str, str] | None:
        if self.db_path is None:
            return None
        cutoff = (datetime.now(UTC) - timedelta(hours=self.cache_ttl_hours)).isoformat()
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT payload_json, request_id, checked_at
                FROM registry_checks
                WHERE identifier_type = ? AND identifier = ? AND source = ? AND checked_at >= ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (identifier_type, identifier, source, cutoff),
            ).fetchone()
            if row is None:
                return None
            return json.loads(row["payload_json"]), str(row["request_id"]), str(row["checked_at"])
        finally:
            conn.close()

    def _write_cache(
        self,
        identifier_type: str,
        identifier: str,
        source: str,
        request_id: str,
        payload: dict[str, Any],
    ) -> str:
        now_iso = datetime.now(UTC).isoformat()
        if self.db_path is None:
            return now_iso
        conn = get_connection(self.db_path)
        try:
            conn.execute(
                """
                INSERT INTO registry_checks
                    (identifier_type, identifier, source, request_id, payload_json, checked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    identifier_type,
                    identifier,
                    source,
                    request_id,
                    json.dumps(payload, ensure_ascii=False),
                    now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return now_iso

    def lookup_vat_by_nip(
        self,
        nip: str,
        query_date: date | None = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        clean_nip = normalize_and_validate_nip(nip)
        if not force_refresh:
            cached = self._read_cache("NIP", clean_nip, "vat_mf")
            if cached is not None:
                payload, req_id, checked_at = cached
                return {
                    "found": bool((payload.get("result") or {}).get("subject")),
                    "payload": payload,
                    "request_id": req_id,
                    "from_cache": True,
                    "checked_at": checked_at,
                }

        day_str = (query_date or date.today()).strftime("%Y-%m-%d")
        url = f"{VAT_API_BASE}/api/search/nip/{clean_nip}"
        client, should_close = self._get_http()
        try:
            resp = client.get(url, params={"date": day_str})
        except httpx.HTTPError as exc:
            raise RegistryUnavailableError(
                f"Błąd połączenia z Białą Listą VAT MF: {exc}"
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code == 429:
            raise RegistryRateLimitError(
                "Przekroczono dzienny limit zapytań Białej Listy VAT MF (HTTP 429 / WL-191)."
            )
        if resp.status_code >= 500:
            raise RegistryUnavailableError(
                f"Usługa Białej Listy VAT MF jest chwilowo niedostępna (HTTP {resp.status_code})."
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise RegistryUnavailableError(
                f"Nieprawidłowa odpowiedź JSON z Białej Listy VAT MF (HTTP {resp.status_code})."
            ) from exc

        if resp.status_code == 400:
            err_code = str(data.get("code") or "")
            err_msg = str(data.get("message") or resp.text)
            if err_code == "WL-191":
                raise RegistryRateLimitError(f"Limit API Białej Listy VAT ({err_code}): {err_msg}")
            if err_code in {"WL-195", "WL-196"}:
                raise RegistryUnavailableError(
                    f"Trwa aktualizacja bazy Białej Listy VAT ({err_code}): {err_msg}"
                )
            raise InvalidIdentifierError(f"Błąd walidacji NIP w MF ({err_code}): {err_msg}")

        if resp.status_code != 200:
            raise RegistryUnavailableError(
                f"Nieoczekiwany kod odpowiedzi Białej Listy VAT: HTTP {resp.status_code}."
            )

        result = data.get("result") or {}
        req_id = str(result.get("requestId") or "")
        subject = result.get("subject")
        checked_at = self._write_cache("NIP", clean_nip, "vat_mf", req_id, data)
        return {
            "found": subject is not None,
            "payload": data,
            "request_id": req_id,
            "from_cache": False,
            "checked_at": checked_at,
        }

    def lookup_krs(self, krs: str, force_refresh: bool = False) -> dict[str, Any]:
        clean_krs = normalize_and_validate_krs(krs)
        if not force_refresh:
            cached = self._read_cache("KRS", clean_krs, "krs_ms")
            if cached is not None:
                payload, _req_id, checked_at = cached
                return {
                    "found": bool(payload),
                    "payload": payload,
                    "from_cache": True,
                    "checked_at": checked_at,
                }

        client, should_close = self._get_http()
        try:
            resp = None
            for registry_kind in ("P", "S"):
                url = f"{KRS_API_BASE}/api/krs/OdpisAktualny/{clean_krs}"
                try:
                    resp = client.get(
                        url, params={"rejestr": registry_kind, "format": "json"}
                    )
                except httpx.HTTPError as exc:
                    raise RegistryUnavailableError(
                        f"Błąd połączenia z API KRS: {exc}"
                    ) from exc

                if resp.status_code == 200:
                    break
                if resp.status_code == 404:
                    continue
                if resp.status_code >= 500:
                    raise RegistryUnavailableError(
                        f"Usługa API KRS jest chwilowo niedostępna (HTTP {resp.status_code})."
                    )
                raise RegistryUnavailableError(
                    f"Nieoczekiwany kod odpowiedzi API KRS: HTTP {resp.status_code}."
                )
        finally:
            if should_close:
                client.close()

        if resp is None or resp.status_code == 404:
            checked_at = self._write_cache("KRS", clean_krs, "krs_ms", "", {})
            return {
                "found": False,
                "payload": {},
                "from_cache": False,
                "checked_at": checked_at,
            }

        try:
            payload = resp.json()
        except ValueError as exc:
            raise RegistryUnavailableError(
                f"Nieprawidłowa odpowiedź JSON z API KRS: {exc}"
            ) from exc

        checked_at = self._write_cache("KRS", clean_krs, "krs_ms", "", payload)
        return {
            "found": True,
            "payload": payload,
            "from_cache": False,
            "checked_at": checked_at,
        }

    def verify_company(
        self,
        nip: str | None = None,
        krs: str | None = None,
        force_refresh: bool = False,
    ) -> CompanyRegistryProfile:
        clean_nip = normalize_and_validate_nip(nip) if (nip or "").strip() else ""
        clean_krs = normalize_and_validate_krs(krs) if (krs or "").strip() else ""

        if not clean_nip and not clean_krs:
            raise InvalidIdentifierError("Podaj poprawny numer NIP lub KRS do weryfikacji.")

        profile = CompanyRegistryProfile(nip=clean_nip, krs=clean_krs)
        sources_used: list[str] = []
        cache_flags: list[bool] = []
        checked_at = ""

        # 1. Biała Lista VAT MF (when NIP provided)
        if clean_nip:
            vat_res = self.lookup_vat_by_nip(clean_nip, force_refresh=force_refresh)
            cache_flags.append(bool(vat_res["from_cache"]))
            checked_at = str(vat_res["checked_at"])
            profile.vat_request_id = str(vat_res["request_id"])
            sources_used.append("Biała Lista VAT (MF)")
            if vat_res["found"]:
                subject = (vat_res["payload"].get("result") or {}).get("subject") or {}
                profile.name = str(subject.get("name") or "").strip()
                profile.vat_status = str(subject.get("statusVat") or "").strip()
                profile.regon = str(subject.get("regon") or "").strip()
                profile.address = str(
                    subject.get("workingAddress") or subject.get("residenceAddress") or ""
                ).strip()
                profile.vat_representatives = _parse_vat_persons(subject)
                vat_krs = str(subject.get("krs") or "").strip()
                if vat_krs and not clean_krs:
                    try:
                        clean_krs = normalize_and_validate_krs(vat_krs)
                        profile.krs = clean_krs
                    except InvalidIdentifierError:
                        pass
            else:
                profile.vat_status = "Niezarejestrowany"

        # 2. Otwarte API KRS (when KRS provided or resolved from VAT Whitelist)
        if clean_krs:
            krs_res = self.lookup_krs(clean_krs, force_refresh=force_refresh)
            cache_flags.append(bool(krs_res["from_cache"]))
            checked_at = str(krs_res["checked_at"]) or checked_at
            sources_used.append("Otwarte API KRS (MS)")
            if krs_res["found"]:
                parsed = _parse_krs_payload(krs_res["payload"])
                profile.name = parsed["name"] or profile.name
                profile.legal_form = parsed["legal_form"]
                profile.nip = parsed["nip"] or profile.nip
                profile.regon = parsed["regon"] or profile.regon
                profile.address = parsed["address"] or profile.address
                profile.voivodeship = parsed["voivodeship"] or profile.voivodeship
                profile.city = parsed["city"] or profile.city
                profile.share_capital = parsed["share_capital"]
                profile.representation_rule = parsed["representation_rule"]
                profile.krs_board_roles = parsed["krs_board_roles"]
                profile.pkd_codes = parsed["pkd_codes"]
                profile.krs_warnings = parsed["krs_warnings"]
                profile.krs_status = parsed["krs_status"]
            else:
                profile.krs_status = "NIE ZNALEZIONO"

            # If started from KRS only and KRS returned a NIP, optionally enrich VAT status
            if not clean_nip and profile.nip:
                try:
                    vat_extra = self.lookup_vat_by_nip(profile.nip, force_refresh=force_refresh)
                    sources_used.append("Biała Lista VAT (MF)")
                    profile.vat_request_id = str(vat_extra["request_id"])
                    if vat_extra["found"]:
                        subj = (vat_extra["payload"].get("result") or {}).get("subject") or {}
                        profile.vat_status = str(subj.get("statusVat") or "").strip()
                        profile.vat_representatives = _parse_vat_persons(subj)
                    else:
                        profile.vat_status = "Niezarejestrowany"
                except (InvalidIdentifierError, RegistryRateLimitError, RegistryUnavailableError):
                    pass

        profile.sources_used = sources_used
        profile.from_cache = bool(cache_flags) and all(cache_flags)
        profile.checked_at = checked_at or datetime.now(UTC).isoformat()
        return profile
