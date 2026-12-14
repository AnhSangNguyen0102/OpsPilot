import pytest

from opspilot.config import Settings, get_settings


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("LOG_LEVEL", raising=False)

    settings = Settings(_env_file=None)

    assert settings.ENV == "local"
    assert settings.LOG_LEVEL == "INFO"


def test_settings_env_var_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    settings = Settings(_env_file=None)

    assert settings.ENV == "production"
    assert settings.LOG_LEVEL == "DEBUG"


def test_get_settings_returns_settings_instance() -> None:
    assert isinstance(get_settings(), Settings)
