from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class ShopliteSettings(BaseSettings):
    """Runtime configuration for every ShopLite service, read from environment variables.

    The defaults point at services on localhost so a single service can run outside Docker.
    docker compose and the Helm chart override the hostnames.
    """

    DATABASE_URL: str = "postgresql+asyncpg://shoplite:shoplite-local@localhost:5432/shoplite"
    REDIS_URL: str = "redis://localhost:6379/0"
    INVENTORY_URL: str = "http://localhost:8002"
    PAYMENTS_URL: str = "http://localhost:8003"
    PAYMENT_PROVIDER_URL: str = "http://localhost:8004"

    LOG_LEVEL: str = "INFO"
    # Mounts the unauthenticated /admin/faults endpoint (task 2.1). Never expose it publicly.
    FAULTS_ENABLED: bool = False
    # Where the fault config is kept so it survives a container restart (an emptyDir path).
    FAULTS_STATE_FILE: Path | None = None

    # Timeout in seconds for every outgoing HTTP call between services.
    HTTP_TIMEOUT_S: float = 5.0
    # Timeout in seconds for each Redis command; past it the cache is skipped, not fatal.
    REDIS_TIMEOUT_S: float = 2.0
    # How long product catalog entries (name, price) stay in Redis.
    CATALOG_CACHE_TTL_S: int = 300

    model_config = SettingsConfigDict(env_prefix="SHOPLITE_", extra="ignore")
