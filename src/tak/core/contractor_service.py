"""Contractor database CRUD, multi-criteria search, quarantine queue, import/export, and history."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from tak.core.registry_client import (
    CompanyRegistryProfile,
    InvalidIdentifierError,
    normalize_and_validate_krs,
    normalize_and_validate_nip,
)
from tak.db import get_connection, init_db

VALID_STATUSES = {"active", "quarantine", "blacklisted"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_optional_nip(raw: str | None) -> str | None:
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    try:
        return normalize_and_validate_nip(cleaned)
    except InvalidIdentifierError:
        digits = "".join(ch for ch in cleaned if ch.isdigit())
        return digits or None


def _normalize_optional_krs(raw: str | None) -> str:
    cleaned = (raw or "").strip()
    if not cleaned:
        return ""
    try:
        return normalize_and_validate_krs(cleaned)
    except InvalidIdentifierError:
        return "".join(ch for ch in cleaned if ch.isdigit())


class ContractorService:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        init_db(db_path)

    def list_trades(self) -> list[dict[str, str]]:
        conn = get_connection(self.db_path)
        try:
            rows = conn.execute("SELECT code, name FROM trades ORDER BY code").fetchall()
            return [{"code": r["code"], "name": r["name"]} for r in rows]
        finally:
            conn.close()

    def _hydrate_contractor(self, conn, row) -> dict[str, Any]:
        cid = row["id"]
        contacts = [
            {
                "id": c["id"],
                "full_name": c["full_name"],
                "role": c["role"],
                "email": c["email"],
                "phone": c["phone"],
                "is_primary": bool(c["is_primary"]),
            }
            for c in conn.execute(
                "SELECT * FROM contacts WHERE contractor_id = ? ORDER BY is_primary DESC, id ASC",
                (cid,),
            ).fetchall()
        ]
        trades = [
            {"trade_code": t["trade_code"], "scope_tags": t["scope_tags"]}
            for t in conn.execute(
                "SELECT trade_code, scope_tags FROM contractor_trades WHERE contractor_id = ?",
                (cid,),
            ).fetchall()
        ]
        history = [
            {
                "id": h["id"],
                "project_code": h["project_code"],
                "package_code": h["package_code"],
                "company_name": h["company_name"],
                "email_sent_to": h["email_sent_to"],
                "sent_at": h["sent_at"],
                "stage": h["stage"],
                "audit_status": h["audit_status"],
                "nda_status": h["nda_status"],
                "offer_received": bool(h["offer_received"]),
                "offer_amount_pln": h["offer_amount_pln"],
                "notes": h["notes"],
            }
            for h in conn.execute(
                "SELECT * FROM rfq_history WHERE contractor_id = ? ORDER BY id DESC",
                (cid,),
            ).fetchall()
        ]
        rfq_count = len(history)
        offer_count = sum(1 for h in history if h["offer_received"])
        last_rfq_at = history[0]["sent_at"] if history else ""

        return {
            "id": cid,
            "name": row["name"],
            "nip": row["nip"] or "",
            "krs": row["krs"] or "",
            "regon": row["regon"] or "",
            "legal_form": row["legal_form"] or "",
            "voivodeship": row["voivodeship"] or "",
            "city": row["city"] or "",
            "address": row["address"] or "",
            "service_radius_km": row["service_radius_km"],
            "website": row["website"] or "",
            "pkd_codes": json.loads(row["pkd_codes_json"] or "[]"),
            "representation_rule": row["representation_rule"] or "",
            "representatives": json.loads(row["representatives_json"] or "[]"),
            "vat_status": row["vat_status"] or "",
            "krs_status": row["krs_status"] or "",
            "rating": int(row["rating"] or 0),
            "status": row["status"],
            "notes": row["notes"] or "",
            "last_verified_at": row["last_verified_at"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "contacts": contacts,
            "trades": trades,
            "history": history,
            "rfq_count": rfq_count,
            "offer_count": offer_count,
            "last_rfq_at": last_rfq_at,
        }

    def get_contractor(self, contractor_id: int) -> dict[str, Any]:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM contractors WHERE id = ?", (contractor_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Nie znaleziono kontrahenta o ID={contractor_id}.")
            return self._hydrate_contractor(conn, row)
        finally:
            conn.close()

    def _replace_relations(
        self,
        conn,
        contractor_id: int,
        contacts: list[dict[str, Any]] | None,
        trades: list[dict[str, Any]] | None,
    ) -> None:
        if contacts is not None:
            conn.execute("DELETE FROM contacts WHERE contractor_id = ?", (contractor_id,))
            for idx, c in enumerate(contacts):
                full_name = str(c.get("full_name") or "").strip()
                email = str(c.get("email") or "").strip()
                phone = str(c.get("phone") or "").strip()
                if not any((full_name, email, phone)):
                    continue
                conn.execute(
                    """
                    INSERT INTO contacts (contractor_id, full_name, role, email, phone, is_primary)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        contractor_id,
                        full_name or email or "Kontakt",
                        str(c.get("role") or "").strip(),
                        email,
                        phone,
                        1 if c.get("is_primary") or idx == 0 else 0,
                    ),
                )
        if trades is not None:
            conn.execute("DELETE FROM contractor_trades WHERE contractor_id = ?", (contractor_id,))
            seen_codes: set[str] = set()
            for t in trades:
                code = str(t.get("trade_code") or "").strip().upper()
                if not code or code in seen_codes:
                    continue
                seen_codes.add(code)
                conn.execute(
                    """
                    INSERT INTO contractor_trades (contractor_id, trade_code, scope_tags)
                    VALUES (?, ?, ?)
                    """,
                    (contractor_id, code, str(t.get("scope_tags") or "").strip()),
                )

    def create_contractor(self, data: dict[str, Any]) -> dict[str, Any]:
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("Nazwa firmy jest wymagana.")

        status = str(data.get("status") or "active").strip().lower()
        if status not in VALID_STATUSES:
            status = "active"

        now = _now_iso()
        nip_val = _normalize_optional_nip(data.get("nip"))
        krs_val = _normalize_optional_krs(data.get("krs"))

        conn = get_connection(self.db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO contractors (
                    name, nip, krs, regon, legal_form, voivodeship, city, address,
                    service_radius_km, website, pkd_codes_json, representation_rule,
                    representatives_json, vat_status, krs_status, rating, status, notes,
                    last_verified_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    nip_val,
                    krs_val,
                    str(data.get("regon") or "").strip(),
                    str(data.get("legal_form") or "").strip(),
                    str(data.get("voivodeship") or "").strip().lower(),
                    str(data.get("city") or "").strip(),
                    str(data.get("address") or "").strip(),
                    data.get("service_radius_km"),
                    str(data.get("website") or "").strip(),
                    json.dumps(data.get("pkd_codes") or [], ensure_ascii=False),
                    str(data.get("representation_rule") or "").strip(),
                    json.dumps(data.get("representatives") or [], ensure_ascii=False),
                    str(data.get("vat_status") or "").strip(),
                    str(data.get("krs_status") or "").strip(),
                    max(0, min(5, int(data.get("rating") or 0))),
                    status,
                    str(data.get("notes") or "").strip(),
                    str(data.get("last_verified_at") or "").strip(),
                    now,
                    now,
                ),
            )
            cid = int(cur.lastrowid)
            self._replace_relations(conn, cid, data.get("contacts"), data.get("trades"))
            conn.commit()
            row = conn.execute("SELECT * FROM contractors WHERE id = ?", (cid,)).fetchone()
            return self._hydrate_contractor(conn, row)
        finally:
            conn.close()

    def update_contractor(self, contractor_id: int, data: dict[str, Any]) -> dict[str, Any]:
        existing = self.get_contractor(contractor_id)
        merged = {**existing, **data}
        status = str(merged.get("status") or "active").strip().lower()
        if status not in VALID_STATUSES:
            status = existing["status"]

        nip_val = _normalize_optional_nip(merged.get("nip"))
        krs_val = _normalize_optional_krs(merged.get("krs"))
        now = _now_iso()

        conn = get_connection(self.db_path)
        try:
            conn.execute(
                """
                UPDATE contractors SET
                    name = ?, nip = ?, krs = ?, regon = ?, legal_form = ?,
                    voivodeship = ?, city = ?, address = ?, service_radius_km = ?,
                    website = ?, pkd_codes_json = ?, representation_rule = ?,
                    representatives_json = ?, vat_status = ?, krs_status = ?,
                    rating = ?, status = ?, notes = ?, last_verified_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    str(merged["name"]).strip(),
                    nip_val,
                    krs_val,
                    str(merged.get("regon") or "").strip(),
                    str(merged.get("legal_form") or "").strip(),
                    str(merged.get("voivodeship") or "").strip().lower(),
                    str(merged.get("city") or "").strip(),
                    str(merged.get("address") or "").strip(),
                    merged.get("service_radius_km"),
                    str(merged.get("website") or "").strip(),
                    json.dumps(merged.get("pkd_codes") or [], ensure_ascii=False),
                    str(merged.get("representation_rule") or "").strip(),
                    json.dumps(merged.get("representatives") or [], ensure_ascii=False),
                    str(merged.get("vat_status") or "").strip(),
                    str(merged.get("krs_status") or "").strip(),
                    max(0, min(5, int(merged.get("rating") or 0))),
                    status,
                    str(merged.get("notes") or "").strip(),
                    str(merged.get("last_verified_at") or "").strip(),
                    now,
                    contractor_id,
                ),
            )
            self._replace_relations(
                conn,
                contractor_id,
                data.get("contacts") if "contacts" in data else None,
                data.get("trades") if "trades" in data else None,
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM contractors WHERE id = ?", (contractor_id,)
            ).fetchone()
            return self._hydrate_contractor(conn, row)
        finally:
            conn.close()

    def delete_contractor(self, contractor_id: int) -> None:
        conn = get_connection(self.db_path)
        try:
            conn.execute("DELETE FROM contractors WHERE id = ?", (contractor_id,))
            conn.commit()
        finally:
            conn.close()

    def set_status(self, contractor_id: int, status: str) -> dict[str, Any]:
        status_clean = status.strip().lower()
        if status_clean not in VALID_STATUSES:
            raise ValueError(f"Nieprawidłowy status kontrahenta: {status}")
        return self.update_contractor(contractor_id, {"status": status_clean})

    def promote_from_quarantine(self, contractor_id: int) -> dict[str, Any]:
        return self.set_status(contractor_id, "active")

    def apply_registry_profile(
        self, contractor_id: int, profile: CompanyRegistryProfile
    ) -> dict[str, Any]:
        existing = self.get_contractor(contractor_id)
        reps = profile.vat_representatives or profile.krs_board_roles
        return self.update_contractor(
            contractor_id,
            {
                "name": profile.name or existing["name"],
                "nip": profile.nip or existing["nip"],
                "krs": profile.krs or existing["krs"],
                "regon": profile.regon or existing["regon"],
                "legal_form": profile.legal_form or existing["legal_form"],
                "voivodeship": profile.voivodeship or existing["voivodeship"],
                "city": profile.city or existing["city"],
                "address": profile.address or existing["address"],
                "pkd_codes": profile.pkd_codes or existing["pkd_codes"],
                "representation_rule": (
                    profile.representation_rule or existing["representation_rule"]
                ),
                "representatives": reps or existing["representatives"],
                "vat_status": profile.vat_status or existing["vat_status"],
                "krs_status": profile.krs_status or existing["krs_status"],
                "last_verified_at": profile.checked_at,
            },
        )

    def upsert_from_registry(
        self,
        profile: CompanyRegistryProfile,
        trades: list[dict[str, str]] | None = None,
        contacts: list[dict[str, Any]] | None = None,
        status: str = "active",
    ) -> dict[str, Any]:
        conn = get_connection(self.db_path)
        try:
            existing_row = None
            if profile.nip:
                existing_row = conn.execute(
                    "SELECT id FROM contractors WHERE nip = ?", (profile.nip,)
                ).fetchone()
            if existing_row is None and profile.krs:
                existing_row = conn.execute(
                    "SELECT id FROM contractors WHERE krs = ?", (profile.krs,)
                ).fetchone()
        finally:
            conn.close()

        if existing_row is not None:
            cid = int(existing_row["id"])
            updated = self.apply_registry_profile(cid, profile)
            if trades or contacts:
                patch: dict[str, Any] = {}
                if trades:
                    patch["trades"] = trades
                if contacts:
                    patch["contacts"] = contacts
                updated = self.update_contractor(cid, patch)
            return updated

        reps = profile.vat_representatives or profile.krs_board_roles
        return self.create_contractor(
            {
                "name": profile.name or f"Podmiot {profile.nip or profile.krs}",
                "nip": profile.nip,
                "krs": profile.krs,
                "regon": profile.regon,
                "legal_form": profile.legal_form,
                "voivodeship": profile.voivodeship,
                "city": profile.city,
                "address": profile.address,
                "pkd_codes": profile.pkd_codes,
                "representation_rule": profile.representation_rule,
                "representatives": reps,
                "vat_status": profile.vat_status,
                "krs_status": profile.krs_status,
                "status": status,
                "last_verified_at": profile.checked_at,
                "trades": trades or [],
                "contacts": contacts or [],
            }
        )

    def search_contractors(
        self,
        query: str = "",
        trade_code: str = "",
        voivodeship: str = "",
        min_rating: int = 0,
        status: str = "active",
        only_with_offers: bool = False,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if status and status != "all":
            clauses.append("c.status = ?")
            params.append(status.strip().lower())

        if voivodeship.strip():
            clauses.append("LOWER(c.voivodeship) LIKE ?")
            params.append(f"%{voivodeship.strip().lower()}%")

        if min_rating > 0:
            clauses.append("c.rating >= ?")
            params.append(int(min_rating))

        if trade_code.strip():
            clauses.append(
                "EXISTS (SELECT 1 FROM contractor_trades ct "
                "WHERE ct.contractor_id = c.id AND UPPER(ct.trade_code) = ?)"
            )
            params.append(trade_code.strip().upper())

        if only_with_offers:
            clauses.append(
                "EXISTS (SELECT 1 FROM rfq_history rh "
                "WHERE rh.contractor_id = c.id AND rh.offer_received = 1)"
            )

        q = query.strip().lower()
        if q:
            like = f"%{q}%"
            clauses.append(
                "("
                "LOWER(c.name) LIKE ? OR "
                "LOWER(COALESCE(c.nip, '')) LIKE ? OR "
                "LOWER(c.krs) LIKE ? OR "
                "LOWER(c.city) LIKE ? OR "
                "LOWER(c.notes) LIKE ? OR "
                "EXISTS (SELECT 1 FROM contractor_trades ct2 "
                "WHERE ct2.contractor_id = c.id AND LOWER(ct2.scope_tags) LIKE ?) OR "
                "EXISTS (SELECT 1 FROM contacts co "
                "WHERE co.contractor_id = c.id AND "
                "(LOWER(co.email) LIKE ? OR LOWER(co.full_name) LIKE ?))"
                ")"
            )
            params.extend([like] * 8)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT c.* FROM contractors c {where_sql} "
            "ORDER BY c.rating DESC, LOWER(c.name) ASC"
        )

        conn = get_connection(self.db_path)
        try:
            rows = conn.execute(sql, params).fetchall()
            return [self._hydrate_contractor(conn, row) for row in rows]
        finally:
            conn.close()

    def find_contractor_by_email_or_nip(
        self, email: str = "", nip: str = "", company_name: str = ""
    ) -> int | None:
        conn = get_connection(self.db_path)
        try:
            clean_nip = _normalize_optional_nip(nip)
            if clean_nip:
                row = conn.execute(
                    "SELECT id FROM contractors WHERE nip = ?", (clean_nip,)
                ).fetchone()
                if row:
                    return int(row["id"])
            if email.strip():
                row = conn.execute(
                    "SELECT contractor_id FROM contacts WHERE LOWER(email) = ? LIMIT 1",
                    (email.strip().lower(),),
                ).fetchone()
                if row:
                    return int(row["contractor_id"])
            if company_name.strip():
                row = conn.execute(
                    "SELECT id FROM contractors WHERE LOWER(name) = ? LIMIT 1",
                    (company_name.strip().lower(),),
                ).fetchone()
                if row:
                    return int(row["id"])
            return None
        finally:
            conn.close()

    def record_rfq_interaction(
        self,
        project_code: str,
        package_code: str,
        company_name: str,
        email_sent_to: str,
        sent_at: str,
        stage: int = 1,
        audit_status: str = "PASS",
        nda_status: str = "N/D",
        offer_received: bool = False,
        offer_amount_pln: float | None = None,
        notes: str = "",
        contractor_id: int | None = None,
    ) -> int:
        resolved_cid = contractor_id or self.find_contractor_by_email_or_nip(
            email=email_sent_to, company_name=company_name
        )
        conn = get_connection(self.db_path)
        try:
            existing = conn.execute(
                """
                SELECT id FROM rfq_history
                WHERE project_code = ? AND package_code = ? AND LOWER(email_sent_to) = ?
                ORDER BY id DESC LIMIT 1
                """,
                (project_code, package_code.upper(), email_sent_to.strip().lower()),
            ).fetchone()
            if existing is not None:
                hid = int(existing["id"])
                conn.execute(
                    """
                    UPDATE rfq_history SET
                        contractor_id = COALESCE(?, contractor_id),
                        company_name = ?,
                        sent_at = ?,
                        stage = ?,
                        audit_status = ?,
                        nda_status = ?,
                        offer_received = ?,
                        offer_amount_pln = ?,
                        notes = ?
                    WHERE id = ?
                    """,
                    (
                        resolved_cid,
                        company_name.strip(),
                        sent_at,
                        stage,
                        audit_status,
                        nda_status,
                        1 if offer_received else 0,
                        offer_amount_pln,
                        notes,
                        hid,
                    ),
                )
                conn.commit()
                return hid

            cur = conn.execute(
                """
                INSERT INTO rfq_history (
                    project_code, package_code, contractor_id, company_name,
                    email_sent_to, sent_at, stage, audit_status, nda_status,
                    offer_received, offer_amount_pln, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    project_code,
                    package_code.upper(),
                    resolved_cid,
                    company_name.strip(),
                    email_sent_to.strip(),
                    sent_at,
                    stage,
                    audit_status,
                    nda_status,
                    1 if offer_received else 0,
                    offer_amount_pln,
                    notes,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def update_rfq_interaction(
        self,
        interaction_id: int,
        offer_received: bool | None = None,
        offer_amount_pln: float | None = None,
        nda_status: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        conn = get_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT * FROM rfq_history WHERE id = ?", (interaction_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Brak wpisu historii ID={interaction_id}.")
            next_offer = row["offer_received"] if offer_received is None else int(offer_received)
            next_amount = row["offer_amount_pln"] if offer_amount_pln is None else offer_amount_pln
            next_nda = row["nda_status"] if nda_status is None else nda_status
            next_notes = row["notes"] if notes is None else notes
            conn.execute(
                """
                UPDATE rfq_history
                SET offer_received = ?, offer_amount_pln = ?, nda_status = ?, notes = ?
                WHERE id = ?
                """,
                (next_offer, next_amount, next_nda, next_notes, interaction_id),
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM rfq_history WHERE id = ?", (interaction_id,)
            ).fetchone()
            return dict(updated)
        finally:
            conn.close()

    def import_contractors_from_table(
        self,
        file_bytes: bytes,
        filename: str,
        default_status: str = "quarantine",
    ) -> dict[str, Any]:
        ext = Path(filename).suffix.lower()
        rows_raw: list[dict[str, str]] = []

        if ext == ".csv":
            decoded = ""
            for enc in ("utf-8-sig", "utf-8", "cp1250", "latin-1"):
                try:
                    decoded = file_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            first_line = decoded.splitlines()[0] if decoded.splitlines() else ""
            delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
            reader = csv.DictReader(io.StringIO(decoded), delimiter=delimiter)
            for row in reader:
                rows_raw.append(
                    {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
                )
        elif ext in {".xlsx", ".xlsm"}:
            wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
            try:
                ws = wb.active
                it = ws.iter_rows(values_only=True)
                headers = [str(h or "").strip().lower() for h in next(it, ())]
                for vals in it:
                    if not any(v is not None and str(v).strip() != "" for v in vals):
                        continue
                    row_dict = {}
                    for h, v in zip(headers, vals, strict=False):
                        if h:
                            row_dict[h] = "" if v is None else str(v).strip()
                    rows_raw.append(row_dict)
            finally:
                wb.close()
        else:
            raise ValueError("Obsługiwane są wyłącznie pliki .csv oraz .xlsx.")

        def _pick(r: dict[str, str], *keys: str) -> str:
            for k in keys:
                if r.get(k):
                    return r[k]
            return ""

        inserted = 0
        updated = 0
        skipped = 0
        errors: list[str] = []

        for idx, r in enumerate(rows_raw, start=1):
            name = _pick(r, "nazwa", "firma", "name", "company", "kontrahent")
            nip_raw = _pick(r, "nip")
            if not name and not nip_raw:
                skipped += 1
                continue

            nip_norm = _normalize_optional_nip(nip_raw)
            trade_code = _pick(r, "branża", "branza", "pakiet", "trade", "trade_code").upper()
            scope = _pick(r, "zakres", "technologia", "scope", "scope_tags")
            email = _pick(r, "email", "e-mail", "mail")
            phone = _pick(r, "telefon", "tel", "phone")
            contact_name = _pick(r, "kontakt", "osoba", "osoba kontaktowa", "contact")
            rating_raw = _pick(r, "ocena", "rating")
            try:
                rating = int(float(rating_raw)) if rating_raw else 0
            except ValueError:
                rating = 0

            payload = {
                "name": name or f"Firma NIP {nip_norm}",
                "nip": nip_norm,
                "krs": _pick(r, "krs"),
                "regon": _pick(r, "regon"),
                "voivodeship": _pick(r, "województwo", "wojewodztwo", "region", "voivodeship"),
                "city": _pick(r, "miasto", "city"),
                "address": _pick(r, "adres", "address"),
                "website": _pick(r, "www", "strona", "website"),
                "notes": _pick(r, "uwagi", "notes"),
                "rating": rating,
                "status": default_status,
                "trades": (
                    [{"trade_code": trade_code, "scope_tags": scope}] if trade_code else []
                ),
                "contacts": (
                    [
                        {
                            "full_name": contact_name or email or "Kontakt",
                            "email": email,
                            "phone": phone,
                            "is_primary": True,
                        }
                    ]
                    if any((contact_name, email, phone))
                    else []
                ),
            }

            try:
                existing_id = self.find_contractor_by_email_or_nip(
                    nip=nip_norm or "", company_name=payload["name"]
                )
                if existing_id is not None:
                    self.update_contractor(existing_id, payload)
                    updated += 1
                else:
                    self.create_contractor(payload)
                    inserted += 1
            except Exception as exc:
                errors.append(f"Wiersz {idx}: {exc}")

        return {
            "inserted": inserted,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
        }

    def export_contractors_csv(self, contractors: list[dict[str, Any]]) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";")
        writer.writerow(
            [
                "Nazwa",
                "NIP",
                "KRS",
                "Status",
                "Województwo",
                "Miasto",
                "Branże",
                "Zakres",
                "E-mail",
                "Telefon",
                "Ocena",
                "Zapytania",
                "Oferty",
            ]
        )
        for c in contractors:
            primary_contact = c["contacts"][0] if c.get("contacts") else {}
            trade_codes = ", ".join(t["trade_code"] for t in c.get("trades", []))
            scopes = ", ".join(t["scope_tags"] for t in c.get("trades", []) if t.get("scope_tags"))
            writer.writerow(
                [
                    c.get("name", ""),
                    c.get("nip", ""),
                    c.get("krs", ""),
                    c.get("status", ""),
                    c.get("voivodeship", ""),
                    c.get("city", ""),
                    trade_codes,
                    scopes,
                    primary_contact.get("email", ""),
                    primary_contact.get("phone", ""),
                    c.get("rating", 0),
                    c.get("rfq_count", 0),
                    c.get("offer_count", 0),
                ]
            )
        return buf.getvalue()

    @staticmethod
    def generate_anonymous_search_queries(
        trade_name: str,
        scope: str = "",
        voivodeship: str = "",
        city: str = "",
    ) -> dict[str, Any]:
        """Generate 100% anonymous Google search queries & LLM prompt without any tender data."""
        trade_clean = (trade_name or "podwykonawca budowlany").strip()
        scope_clean = (scope or "").strip()
        region_parts = [p.strip() for p in (city, voivodeship) if p and p.strip()]
        region = " ".join(region_parts) or "Polska"

        core_terms = " ".join(p for p in (trade_clean, scope_clean) if p)
        queries = [
            f'"{core_terms}" {region} wykonawca kontakt NIP',
            f'{core_terms} {region} "zapytania ofertowe" OR "wycena"',
            f'{core_terms} podwykonawca {region} realizacje',
        ]
        llm_prompt = (
            "Wyszukaj 8–12 aktywnych firm budowlanych w Polsce spełniających poniższe kryteria:\n"
            f"- Branża: {trade_clean}\n"
            + (f"- Szczegółowy zakres / technologia: {scope_clean}\n" if scope_clean else "")
            + f"- Lokalizacja / zasięg: {region}\n"
            "Zwróć wynik w tabeli CSV (rozdzielonej średnikiem): "
            "Nazwa;NIP;Miasto;Województwo;Strona WWW;E-mail ofertowy;Telefon.\n"
            "Uwaga: zapytanie ma charakter wyłącznie rynkowy (brak danych konkretnego przetargu)."
        )
        return {"queries": queries, "llm_prompt": llm_prompt}
