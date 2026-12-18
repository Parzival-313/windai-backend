import pytest
from pydantic import ValidationError

from app.core.config import Settings

SECRET = "s" * 40


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, jwt_secret=SECRET, **overrides)


def test_cors_origins_split_from_comma_string():
    s = _settings(cors_origins="http://a.test, http://b.test")
    assert s.cors_origins == ["http://a.test", "http://b.test"]


def test_cors_wildcard_rejected():
    with pytest.raises(ValidationError):
        _settings(cors_origins="*")


def test_short_jwt_secret_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret="short")


def test_missing_jwt_secret_rejected(monkeypatch):
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_plain_postgres_url_uses_psycopg_driver():
    s = _settings(database_url="postgresql://u:p@h:5432/d")
    assert s.database_url == "postgresql+psycopg://u:p@h:5432/d"


def test_blank_gemini_api_key_normalizes_to_none():
    s = _settings(gemini_api_key="   ")
    assert s.gemini_api_key is None


def test_groq_models_defaults_and_comma_parsing():
    s_default = _settings()
    assert s_default.groq_models == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "openai/gpt-oss-20b",
    ]

    s_custom = _settings(groq_models=" model-a , model-b ,, model-c ")
    assert s_custom.groq_models == ["model-a", "model-b", "model-c"]

    s_empty = _settings(groq_models="   ")
    assert s_empty.groq_models == []


def test_empty_groq_models_logs_startup_warning(monkeypatch, capsys):
    import asyncio

    from app.core.config import get_settings
    from app.main import create_app, lifespan

    monkeypatch.setenv("GROQ_MODELS", "")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_super_secret_should_not_appear")
    get_settings.cache_clear()
    try:
        fresh_app = create_app()

        async def _enter_and_exit():
            async with lifespan(fresh_app):
                pass

        asyncio.run(_enter_and_exit())
    finally:
        get_settings.cache_clear()

    out = capsys.readouterr().out
    assert "GROQ_MODELS is empty" in out
    assert "gsk_super_secret_should_not_appear" not in out
