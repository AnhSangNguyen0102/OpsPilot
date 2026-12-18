from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application runtime configuration loaded from environment variables."""

    ENV: str = "local"
    LOG_LEVEL: str = "INFO"

    # LLM (task 0.5). The key is optional so the app and tests run without it.
    GEMINI_API_KEY: SecretStr | None = None
    LLM_MODEL: str = "gemini-3.8-flash"
    LLM_DB_PATH: str = ".opspilot/llm.sqlite3"
    LLM_CACHE_ENABLED: bool = True

    # When set, every Alertmanager webhook payload is also written here (task 2.5 samples).
    ALERT_CAPTURE_DIR: Path | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


def get_settings() -> Settings:
    """Return a freshly loaded Settings instance."""
    return Settings()
