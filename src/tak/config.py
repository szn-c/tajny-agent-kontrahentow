"""Project configuration models, built-in trades catalog, and initialization helpers."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

DEFAULT_TRADES: list[dict[str, str]] = [
    {"code": "ZEM-01", "name": "Roboty ziemne i makroniwelacja"},
    {"code": "GEO-01", "name": "Geotechnika i fundamenty specjalne"},
    {"code": "KON-01", "name": "Konstrukcja żelbetowa (monolityczna i prefabrykowana)"},
    {"code": "STA-01", "name": "Konstrukcje stalowe i obudowy hal"},
    {"code": "MUR-01", "name": "Roboty murowe i działowe"},
    {"code": "DAC-01", "name": "Dachy, pokrycia i hydroizolacje"},
    {"code": "ELE-01", "name": "Elewacje, fasady i ślusarka otworowa"},
    {"code": "WYK-01", "name": "Roboty wykończeniowe, posadzki, sufity"},
    {"code": "SAN-01", "name": "Instalacje sanitarne, wod-kan i HVAC"},
    {"code": "ELK-01", "name": "Instalacje elektryczne SN/nN i oświetlenie"},
    {"code": "TEL-01", "name": "Teletechnika, SSP, SSWiN i BMS"},
    {"code": "DRO-01", "name": "Drogi, sieci zewnętrzne i zagospodarowanie terenu"},
]


def parse_date_flexible(value: str) -> date | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def format_date_pl(value: str) -> str:
    parsed = parse_date_flexible(value)
    if parsed is None:
        return (value or "").strip()
    return parsed.strftime("%d.%m.%Y")


def sanitize_project_code(code: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (code or "").strip()).strip("-._")
    if not cleaned:
        raise ValueError("Kod projektu nie może być pusty.")
    return cleaned.upper()


class NdaReferenceFile(BaseModel):
    filename: str
    sha256: str = ""

    @field_validator("sha256")
    @classmethod
    def _normalize_sha256(cls, value: str) -> str:
        return (value or "").strip().lower()


class PackageConfig(BaseModel):
    code: str
    name: str
    doc_subfolders: list[str] = Field(default_factory=list)
    docs_url: str = ""

    @field_validator("code")
    @classmethod
    def _normalize_code(cls, value: str) -> str:
        cleaned = (value or "").strip().upper()
        if not cleaned:
            raise ValueError("Kod pakietu nie może być pusty.")
        return cleaned


class DeadlinesConfig(BaseModel):
    offer_deadline: str = ""
    nda_deadline: str = ""

    def offer_deadline_pl(self) -> str:
        return format_date_pl(self.offer_deadline)

    def nda_deadline_pl(self) -> str:
        return format_date_pl(self.nda_deadline)


class ProjectConfig(BaseModel):
    project_code: str
    project_name: str
    requires_nda: bool = False
    sender_name: str = ""
    sender_email: str = ""
    sender_signature: str = ""
    registry_xlsx_path: str = "Rejestr_RFQ.xlsx"
    templates_dir: str = "templates"
    nda_signed_dir: str = "nda_signed"
    drafts_dir: str = "drafts"
    deadlines: DeadlinesConfig = Field(default_factory=DeadlinesConfig)
    packages: list[PackageConfig] = Field(default_factory=list)
    nda_reference_files: list[NdaReferenceFile] = Field(default_factory=list)
    stage1_forbidden_terms: list[str] = Field(default_factory=list)
    archived: bool = False

    @field_validator("project_code")
    @classmethod
    def _validate_project_code(cls, value: str) -> str:
        return sanitize_project_code(value)

    @field_validator("project_name")
    @classmethod
    def _validate_project_name(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not cleaned:
            raise ValueError("Nazwa projektu nie może być pusta.")
        return cleaned

    def find_package(self, package_code: str) -> PackageConfig | None:
        target = (package_code or "").strip().upper()
        for pkg in self.packages:
            if pkg.code == target:
                return pkg
        return None


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def compute_bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def load_project_config(project_dir: Path) -> ProjectConfig:
    config_file = project_dir / "project_config.json"
    if not config_file.is_file():
        raise FileNotFoundError(f"Brak pliku konfiguracyjnego: {config_file}")
    raw = json.loads(config_file.read_text(encoding="utf-8"))
    return ProjectConfig.model_validate(raw)


def save_project_config(project_dir: Path, config: ProjectConfig) -> Path:
    project_dir.mkdir(parents=True, exist_ok=True)
    config_file = project_dir / "project_config.json"
    tmp_file = project_dir / "project_config.json.tmp"
    tmp_file.write_text(
        json.dumps(config.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_file.replace(config_file)
    return config_file


def list_projects(projects_dir: Path) -> list[ProjectConfig]:
    if not projects_dir.exists():
        return []
    projects: list[ProjectConfig] = []
    for entry in sorted(projects_dir.iterdir()):
        if entry.is_dir() and (entry / "project_config.json").is_file():
            projects.append(load_project_config(entry))
    return projects


def initialize_project(projects_dir: Path, config: ProjectConfig) -> Path:
    from tak.core.template_engine import create_starter_docx_templates
    from tak.core.xlsx_registry import create_registry_template

    project_dir = projects_dir / config.project_code
    project_dir.mkdir(parents=True, exist_ok=True)
    templates_path = project_dir / config.templates_dir
    templates_path.mkdir(parents=True, exist_ok=True)
    (project_dir / config.nda_signed_dir).mkdir(parents=True, exist_ok=True)
    (project_dir / config.drafts_dir).mkdir(parents=True, exist_ok=True)

    save_project_config(project_dir, config)

    registry_file = project_dir / config.registry_xlsx_path
    if not registry_file.exists():
        create_registry_template(registry_file, config)

    if not list(templates_path.glob("*.docx")):
        create_starter_docx_templates(templates_path, config)

    return project_dir
