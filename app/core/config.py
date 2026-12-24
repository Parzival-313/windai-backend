"""Application settings, read from environment variables / `.env`.

pydantic-settings maps each field to an env var of the same name (case-insensitive),
so `database_url` <- DATABASE_URL. Values are validated once at startup: a bad or
missing value stops the app with a clear error instead of failing later.
"""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_GROQ_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Runtime
    environment: str = "development"
    # Render sets RENDER=true by itself. Only there may CF-Connecting-IP be trusted.
    render: bool = False
    log_level: str = "INFO"

    # Infrastructure
    database_url: str = "postgresql+psycopg://aeolus:aeolus@localhost:5433/aeolus"
    redis_url: str = "redis://localhost:6379/0"

    # Auth. JWT_SECRET is required so a misconfigured deployment fails fast.
    jwt_secret: SecretStr = Field(min_length=32)
    access_token_minutes: int = Field(default=30, ge=1, le=24 * 60)
    refresh_token_days: int = Field(default=7, ge=1, le=90)
    # slowapi / `limits` syntax, applied per client IP to login and change-password.
    login_rate_limit: str = "5/minute"
    # Optional first-start bootstrap: used only while the user table is empty.
    admin_email: str | None = None
    admin_password: SecretStr | None = None

    # Chat (Groq). Optional: without a key only POST /chat fails (503).
    groq_api_key: SecretStr | None = None
    groq_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_GROQ_MODELS)
    )
    chat_rate_limit: str = "20/minute"
    # Optional DSPy-exported summary prompt (scripts/optimize_summary.py). Blank = built-in.
    summary_prompt_file: str | None = None

    # RAG embeddings (Gemini). Optional: without a key /docs/search returns 503 and chat skips RAG.
    gemini_api_key: SecretStr | None = None

    # External wind forecast (Open-Meteo). Optional overrides with safe free-tier defaults.
    open_meteo_base_url: str = "https://api.open-meteo.com/v1/forecast"
    open_meteo_timeout_seconds: float = Field(default=5.0, gt=0.0, le=30.0)
    forecast_cache_ttl_seconds: int = Field(default=1800, ge=0, le=86400)
    forecast_stale_ttl_seconds: int = Field(default=86400, ge=60, le=604800)

    # Delta Lake lakehouse (read-only at runtime; built offline by scripts/build_lake.py).
    lake_path: Path = Path(__file__).resolve().parents[1] / "data" / "lake"

    # Neo4j knowledge graph. Optional: without NEO4J_URI the graph tools answer
    # GRAPH_UNAVAILABLE ("not configured"); the API itself always starts.
    neo4j_uri: str | None = None
    neo4j_user: str | None = None
    neo4j_password: SecretStr | None = None
    neo4j_database: str = "neo4j"
    neo4j_timeout_seconds: float = Field(default=5.0, gt=0.0, le=60.0)

    # Browser origins allowed to call the API. Comma-separated in the env file.
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # Storage directories (inside the container)
    data_dir: Path = Path("/data/raw")
    cache_dir: Path = Path("/data/cache")
    model_dir: Path = Path("/data/models")
    artifact_dir: Path = Path("/data/artifacts")

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            value = [part.strip() for part in value.split(",") if part.strip()]
        if isinstance(value, list) and "*" in value:
            raise ValueError("CORS_ORIGINS must list explicit origins; '*' is not allowed")
        return value

    @field_validator("groq_models", mode="before")
    @classmethod
    def _split_groq_models(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        if isinstance(value, (list, tuple)):
            return [str(part).strip() for part in value if str(part).strip()]
        return value

    @field_validator(
        "admin_email",
        "admin_password",
        "groq_api_key",
        "gemini_api_key",
        "neo4j_uri",
        "neo4j_user",
        "neo4j_password",
        "summary_prompt_file",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        # `ADMIN_EMAIL=` in .env arrives as "" — treat it as "not set".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url")
    @classmethod
    def _psycopg_driver(cls, value: str) -> str:
        # Accept a plain postgresql:// URL and pin SQLAlchemy to the psycopg 3 driver.
        if value.startswith("postgresql://"):
            return "postgresql+psycopg://" + value.removeprefix("postgresql://")
        return value


@lru_cache
def get_settings() -> Settings:
    """Settings singleton. Tests can call `get_settings.cache_clear()` after changing env."""
    return Settings()  # type: ignore[call-arg]  # values come from the environment
