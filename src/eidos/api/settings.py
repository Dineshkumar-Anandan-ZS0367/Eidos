"""Eidos API settings (env, prefix EIDOS_). Infrastructure only - domain behaviour stays in the DB config."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

UPLOAD_EXTENSIONS = [".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"]
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
PROJECT_ROOT = Path(__file__).resolve().parents[3]


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EIDOS_", env_file=".env", extra="ignore")

    api_host: str = "0.0.0.0"
    api_port: int = 8600
    api_key: str | None = None  # when set: `Authorization: Bearer <key>` required on /v1/*
    api_cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173"
    api_max_upload_mb: int = 1024  # per file
    streamlit_url: str = "http://localhost:8501"
    webui_url: str = "http://localhost:3000"
    web_build_dir: Path = PROJECT_ROOT / "frontend" / "build"  # standalone app (adapter-static) served at /

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in (self.api_cors_origins or "").split(",") if o.strip()]


@lru_cache
def get_api_settings() -> ApiSettings:
    return ApiSettings()
