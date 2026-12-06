"""Local application settings storage (AI harness & optional search API keys)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from tak.paths import get_data_dir

AiProvider = Literal["openai_compatible", "gemini", "ollama"]


class AiSettings(BaseModel):
    enabled: bool = False
    provider: AiProvider = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key: str = ""
    timeout_seconds: float = 25.0

    @field_validator("base_url")
    @classmethod
    def _clean_base_url(cls, value: str) -> str:
        return (value or "").strip().rstrip("/")

    @field_validator("model")
    @classmethod
    def _clean_model(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("api_key")
    @classmethod
    def _clean_api_key(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("timeout_seconds")
    @classmethod
    def _clamp_timeout(cls, value: float) -> float:
        return max(5.0, min(120.0, float(value or 25.0)))


class SearchSettings(BaseModel):
    serper_api_key: str = ""
    brave_api_key: str = ""
    max_queries: int = 4
    results_per_query: int = 10

    @field_validator("serper_api_key", "brave_api_key")
    @classmethod
    def _clean_key(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("max_queries")
    @classmethod
    def _clamp_max_queries(cls, value: int) -> int:
        return max(1, min(6, int(value or 4)))

    @field_validator("results_per_query")
    @classmethod
    def _clamp_results_per_query(cls, value: int) -> int:
        return max(3, min(20, int(value or 10)))


class AppSettings(BaseModel):
    ai: AiSettings = Field(default_factory=AiSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)


def get_settings_path(app_root: Path) -> Path:
    return get_data_dir(app_root) / "settings.json"


def load_settings(app_root: Path) -> AppSettings:
    path = get_settings_path(app_root)
    if not path.is_file():
        return AppSettings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return AppSettings()
        return AppSettings.model_validate(raw)
    except Exception:
        return AppSettings()


def save_settings(app_root: Path, settings: AppSettings) -> AppSettings:
    path = get_settings_path(app_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = settings.model_dump(mode="json")
    fd, tmp_name = tempfile.mkstemp(
        prefix=".settings-", suffix=".json", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return settings


def mask_secret(value: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) >= 8:
        return f"••••{cleaned[-4:]}"
    return "••••"


def is_ai_ready(ai: AiSettings) -> bool:
    if not ai.enabled:
        return False
    if ai.provider == "ollama":
        return bool(ai.base_url and ai.model)
    return bool(ai.api_key and ai.model)


def settings_to_public_dict(settings: AppSettings) -> dict[str, Any]:
    ai = settings.ai
    search = settings.search
    return {
        "ai": {
            "enabled": ai.enabled,
            "ready": is_ai_ready(ai),
            "provider": ai.provider,
            "base_url": ai.base_url,
            "model": ai.model,
            "timeout_seconds": ai.timeout_seconds,
            "has_api_key": bool(ai.api_key),
            "api_key_masked": mask_secret(ai.api_key),
        },
        "search": {
            "max_queries": search.max_queries,
            "results_per_query": search.results_per_query,
            "has_serper_key": bool(search.serper_api_key),
            "serper_key_masked": mask_secret(search.serper_api_key),
            "has_brave_key": bool(search.brave_api_key),
            "brave_key_masked": mask_secret(search.brave_api_key),
        },
    }


def merge_settings_update(current: AppSettings, payload: dict[str, Any]) -> AppSettings:
    ai_in = payload.get("ai") if isinstance(payload.get("ai"), dict) else {}
    search_in = payload.get("search") if isinstance(payload.get("search"), dict) else {}

    ai_data = current.ai.model_dump()
    for field in ("enabled", "provider", "base_url", "model", "timeout_seconds"):
        if field in ai_in and ai_in[field] is not None:
            ai_data[field] = ai_in[field]

    if ai_in.get("clear_api_key"):
        ai_data["api_key"] = ""
    elif isinstance(ai_in.get("api_key"), str) and ai_in["api_key"].strip():
        ai_data["api_key"] = ai_in["api_key"].strip()

    search_data = current.search.model_dump()
    for field in ("max_queries", "results_per_query"):
        if field in search_in and search_in[field] is not None:
            search_data[field] = search_in[field]

    if search_in.get("clear_serper_key"):
        search_data["serper_api_key"] = ""
    elif (
        isinstance(search_in.get("serper_api_key"), str)
        and search_in["serper_api_key"].strip()
    ):
        search_data["serper_api_key"] = search_in["serper_api_key"].strip()

    if search_in.get("clear_brave_key"):
        search_data["brave_api_key"] = ""
    elif (
        isinstance(search_in.get("brave_api_key"), str)
        and search_in["brave_api_key"].strip()
    ):
        search_data["brave_api_key"] = search_in["brave_api_key"].strip()

    return AppSettings(
        ai=AiSettings.model_validate(ai_data),
        search=SearchSettings.model_validate(search_data),
    )
