"""Path resolution helpers supporting source checkouts and PyInstaller bundles."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def get_app_root() -> Path:
    env_home = os.environ.get("TAK_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent

    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "pyproject.toml").is_file():
        return candidate
    return Path.cwd().resolve()


def get_data_dir(app_root: Path | None = None) -> Path:
    root = app_root.resolve() if app_root is not None else get_app_root()
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def get_projects_dir(app_root: Path | None = None) -> Path:
    root = app_root.resolve() if app_root is not None else get_app_root()
    projects_dir = root / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    return projects_dir


def get_db_path(app_root: Path | None = None) -> Path:
    return get_data_dir(app_root) / "tak.db"


def get_static_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "tak" / "web" / "static"
    return Path(__file__).resolve().parent / "web" / "static"
