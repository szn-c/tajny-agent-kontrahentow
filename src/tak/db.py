"""SQLite database initialization and connection helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tak.config import DEFAULT_TRADES

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS trades (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contractors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    nip TEXT UNIQUE,
    krs TEXT DEFAULT '',
    regon TEXT DEFAULT '',
    legal_form TEXT DEFAULT '',
    voivodeship TEXT DEFAULT '',
    city TEXT DEFAULT '',
    address TEXT DEFAULT '',
    service_radius_km INTEGER,
    website TEXT DEFAULT '',
    pkd_codes_json TEXT NOT NULL DEFAULT '[]',
    representation_rule TEXT DEFAULT '',
    representatives_json TEXT NOT NULL DEFAULT '[]',
    vat_status TEXT DEFAULT '',
    krs_status TEXT DEFAULT '',
    rating INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    notes TEXT DEFAULT '',
    last_verified_at TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_contractors_status ON contractors(status);
CREATE INDEX IF NOT EXISTS idx_contractors_voivodeship ON contractors(voivodeship);
CREATE INDEX IF NOT EXISTS idx_contractors_krs ON contractors(krs);

CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contractor_id INTEGER NOT NULL REFERENCES contractors(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,
    role TEXT DEFAULT '',
    email TEXT DEFAULT '',
    phone TEXT DEFAULT '',
    is_primary INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_contacts_contractor ON contacts(contractor_id);

CREATE TABLE IF NOT EXISTS contractor_trades (
    contractor_id INTEGER NOT NULL REFERENCES contractors(id) ON DELETE CASCADE,
    trade_code TEXT NOT NULL,
    scope_tags TEXT DEFAULT '',
    PRIMARY KEY (contractor_id, trade_code)
);

CREATE TABLE IF NOT EXISTS registry_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identifier_type TEXT NOT NULL,
    identifier TEXT NOT NULL,
    source TEXT NOT NULL,
    request_id TEXT DEFAULT '',
    payload_json TEXT NOT NULL,
    checked_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_registry_checks_lookup
    ON registry_checks(identifier_type, identifier, source, checked_at);

CREATE TABLE IF NOT EXISTS rfq_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_code TEXT NOT NULL,
    package_code TEXT NOT NULL,
    contractor_id INTEGER REFERENCES contractors(id) ON DELETE SET NULL,
    company_name TEXT NOT NULL,
    email_sent_to TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    stage INTEGER NOT NULL DEFAULT 1,
    audit_status TEXT DEFAULT '',
    nda_status TEXT DEFAULT '',
    offer_received INTEGER NOT NULL DEFAULT 0,
    offer_amount_pln REAL,
    notes TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_rfq_history_project ON rfq_history(project_code, package_code);
CREATE INDEX IF NOT EXISTS idx_rfq_history_contractor ON rfq_history(contractor_id);
"""


def get_connection(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(db_path: Path) -> None:
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.executemany(
            "INSERT OR IGNORE INTO trades (code, name) VALUES (?, ?)",
            [(item["code"], item["name"]) for item in DEFAULT_TRADES],
        )
        conn.commit()
    finally:
        conn.close()
