"""Infrastructure settings (env). Domain behaviour is NOT configured here - it lives in DB config tables."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EIDOS_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://eidos:eidos@localhost:5432/eidos"
    qdrant_url: str = "http://localhost:6333"
    # Docling Serve location. Set EIDOS_DOCLING_URL to use Docling on another machine (it then overrides the
    # `docling` provider row); EIDOS_DOCLING_API_KEY is sent as X-Api-Key when the server has
    # DOCLING_SERVE_API_KEY set.
    docling_url: str = "http://localhost:5001"
    docling_api_key: str | None = None
    storage_root: Path = Path("./data/store")
    workers: int = 8


@lru_cache
def get_settings() -> Settings:
    return Settings()


def resolve_secret(secret_ref: str | None) -> str | None:
    """Config rows hold only a secret *reference*; the value comes from env EIDOS_SECRET_<REF>."""
    import os

    if not secret_ref:
        return None
    return os.environ.get(f"EIDOS_SECRET_{secret_ref.upper()}")
