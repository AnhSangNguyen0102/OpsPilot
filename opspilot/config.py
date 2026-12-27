from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from opspilot.llm.schemas import ThinkingLevel


class Settings(BaseSettings):
    """Application runtime configuration loaded from environment variables."""

    ENV: str = "local"
    LOG_LEVEL: str = "INFO"

    # LLM (task 0.5). The key is optional so the app and tests run without it.
    GEMINI_API_KEY: SecretStr | None = None
    LLM_MODEL: str = "gemini-helium"
    LLM_DB_PATH: str = ".opspilot/llm.sqlite3"
    LLM_CACHE_ENABLED: bool = True
    LLM_THINKING_LEVEL: ThinkingLevel | None = "low"
    # Embeddings of the runbooks (task 4.4). After a change: uv run index-runbooks
    EMBEDDING_MODEL: str = "gemini-embedding-2"

    # Hard limits of one investigation (task 4.1, plan section 3.1).
    AGENT_MAX_TOOL_CALLS: int = 12
    AGENT_MAX_SECONDS: float = 60.0
    AGENT_MAX_TOKENS: int = 25_000

    # Queue between the webhook and the worker, e.g. redis://127.0.0.1:6380/0. When unset,
    # incidents are stored but nothing investigates them by itself.
    REDIS_URL: str | None = None

    # When set, every Alertmanager webhook payload is also written here (task 2.5 samples).
    ALERT_CAPTURE_DIR: Path | None = None

    # OpsPilot's own database (task 3.1). SQLite locally; in the cluster
    # postgresql+psycopg://user:password@host:5432/opspilot. Create the tables with
    # `uv run alembic upgrade head`.
    DATABASE_URL: str = "sqlite:///.opspilot/opspilot.sqlite3"
    # A firing alert whose fingerprint matches an open incident seen within this many
    # minutes is folded into it instead of opening a new one (plan section 3.1, step 1).
    DEDUPE_WINDOW_MIN: int = 15

    # Telemetry sources of LiveBackend (task 3.2). When a URL is unset, the source is
    # reached through the Kubernetes API server's service proxy (namespace/service:port)
    # with the current kubeconfig: OpsPilot on the host next to k3d needs no port-forward.
    PROMETHEUS_URL: str | None = None
    LOKI_URL: str | None = None
    PROMETHEUS_SERVICE: str = "observability/kps-kube-prometheus-stack-prometheus:9090"
    LOKI_SERVICE: str = "observability/loki:3100"
    TELEMETRY_TIMEOUT_S: float = 10.0

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


def get_settings() -> Settings:
    """Return a freshly loaded Settings instance."""
    return Settings()
