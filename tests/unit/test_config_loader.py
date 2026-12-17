import pytest


def test_empty_optional_secrets_fall_back_to_defaults():
    from app.utils.config_loader import Settings

    settings = Settings(
        _env_file=None,
        GROQ_API_KEY="gsk_test",
        GROQ_MODEL="",
        LANGCHAIN_API_KEY="",
        LANGCHAIN_TRACING_V2="",
        LANGCHAIN_PROJECT="",
        HF_TOKEN="",
    )

    assert settings.GROQ_MODEL == "openai/gpt-oss-20b"
    assert settings.LANGCHAIN_API_KEY is None
    assert settings.LANGCHAIN_TRACING_V2 is False
    assert settings.LANGCHAIN_PROJECT == (
        "CloudDash-MultiAgent-System"
    )
    assert settings.HF_TOKEN is None


def test_empty_groq_key_fails_with_clear_message():
    from pydantic import ValidationError

    from app.utils.config_loader import Settings

    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, GROQ_API_KEY="")

    assert "GROQ_API_KEY is empty" in str(exc_info.value)


def test_missing_groq_key_is_validation_error(monkeypatch):
    from pydantic import ValidationError

    from app.utils.config_loader import Settings

    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)
