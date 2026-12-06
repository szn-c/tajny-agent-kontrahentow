"""Tests for ProjectConfig serialization, project initialization, and SQLite schema."""

from __future__ import annotations

from pathlib import Path

from tak.config import (
    DEFAULT_TRADES,
    ProjectConfig,
    compute_file_sha256,
    format_date_pl,
    initialize_project,
    list_projects,
    load_project_config,
)
from tak.db import get_connection, init_db


def test_default_requires_nda_is_false(sample_non_nda_config: ProjectConfig) -> None:
    assert sample_non_nda_config.requires_nda is False
    assert format_date_pl("2026-12-20") == "20.12.2026"


def test_initialize_project_creates_artifacts(
    tmp_app_root: Path, sample_non_nda_config: ProjectConfig
) -> None:
    projects_dir = tmp_app_root / "projects"
    proj_dir = initialize_project(projects_dir, sample_non_nda_config)

    assert (proj_dir / "project_config.json").is_file()
    assert (proj_dir / "Rejestr_RFQ.xlsx").is_file()
    assert (proj_dir / "templates" / "Zapytanie_Ofertowe_Szablon.docx").is_file()
    assert (proj_dir / "nda_signed").is_dir()
    assert (proj_dir / "drafts").is_dir()

    loaded = load_project_config(proj_dir)
    assert loaded.project_code == "PRJ-STD-01"
    assert loaded.requires_nda is False
    assert len(list_projects(projects_dir)) == 1


def test_compute_file_sha256(tmp_path: Path) -> None:
    f = tmp_path / "nda.pdf"
    f.write_bytes(b"pdf-content")
    digest = compute_file_sha256(f)
    assert len(digest) == 64


def test_init_db_seeds_trades_idempotently(tmp_app_root: Path) -> None:
    db_path = tmp_app_root / "data" / "tak.db"
    init_db(db_path)
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        rows = conn.execute("SELECT code, name FROM trades ORDER BY code").fetchall()
        assert len(rows) == len(DEFAULT_TRADES)
        codes = {r["code"] for r in rows}
        assert "KON-01" in codes
        assert "SAN-01" in codes
    finally:
        conn.close()
