"""Runtime fault injection for ShopLite (task 2.1).

Each service holds one `FaultController`. The internal endpoint `/admin/faults` reads,
replaces or clears its `FaultConfig`; an app-wide dependency applies it to every user request.
Nothing here is exported as a metric or log field: the symptoms (5xx, latency, memory, pool
timeouts) must be what an investigator sees, not a flag that names the cause.

The endpoint has no authentication. It is meant for the cluster network only and is mounted
only when SHOPLITE_FAULTS_ENABLED is true; without it the controller stays healthy forever.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable
from pathlib import Path

import structlog
from fastapi import APIRouter, Depends, FastAPI, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

log = structlog.get_logger()

ADMIN_PREFIX = "/admin"


class FaultConfig(BaseModel):
    """What to break. The default value of every field means "healthy"."""

    model_config = ConfigDict(extra="forbid")

    # Share of user requests that fail with HTTP 500 and a logged traceback.
    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    # Extra time spent inside the service before each user request is handled.
    latency_ms: int = Field(default=0, ge=0, le=30_000)
    # Memory kept alive per user request and never freed until the fault is cleared.
    leak_kib_per_request: int = Field(default=0, ge=0, le=10_240)
    # Shrinks the SQLAlchemy pool to this many connections, no overflow. None = default pool.
    db_pool_size: int | None = Field(default=None, ge=1, le=20)
    # Each DB connection runs pg_sleep for this long before its real query, holding the slot.
    db_hold_ms: int = Field(default=0, ge=0, le=30_000)

    def is_healthy(self) -> bool:
        return self == FaultConfig()


Listener = Callable[[FaultConfig], Awaitable[None]]


class FaultController:
    """Holds the current fault config and the memory leaked under it.

    With `state_file` the config is saved on every change and loaded at start. Pointed at
    the pod's emptyDir, it survives a container restart (an OOMKill does not cure a leak)
    but not a new pod, which is what restart_pods and rollback_deploy create.
    """

    def __init__(self, rng: random.Random | None = None, state_file: Path | None = None) -> None:
        self.config = FaultConfig()
        self._leaked: list[bytes] = []
        self._listeners: list[Listener] = []
        self._rng = rng or random.Random()
        self._state_file = state_file
        if state_file is not None and state_file.exists():
            self.config = FaultConfig.model_validate_json(state_file.read_text())

    def add_listener(self, listener: Listener) -> None:
        """Call `listener` with every new config (the DB layer uses it to resize its pool)."""
        self._listeners.append(listener)

    @property
    def leaked_bytes(self) -> int:
        return sum(len(chunk) for chunk in self._leaked)

    async def apply(self, config: FaultConfig) -> None:
        self.config = config
        if config.leak_kib_per_request == 0:
            # Dropping the references hands the memory back: chunks this large are mmapped.
            self._leaked.clear()
        if self._state_file is not None:
            self._state_file.write_text(config.model_dump_json())
        for listener in self._listeners:
            await listener(config)
        # Debug, not info: an investigator reading the logs must find symptoms, not this.
        log.debug("fault config changed", healthy=config.is_healthy())

    async def before_request(self) -> None:
        """Run the configured faults for one user request. May raise."""
        config = self.config
        if config.leak_kib_per_request:
            # b"x" * n writes every page, so the memory shows up in RSS (bytearray(n) would not).
            self._leaked.append(b"x" * (config.leak_kib_per_request * 1024))
        if config.latency_ms:
            await asyncio.sleep(config.latency_ms / 1000)
        if config.error_rate and self._rng.random() < config.error_rate:
            _apply_discount(total_cents=100, items=0)


def _apply_discount(total_cents: int, items: int) -> int:
    # Fails the way a real arithmetic bug would: ZeroDivisionError with a traceback.
    return total_cents // items


def install_faults(
    app: FastAPI,
    skip: Callable[[str], bool],
    mount_admin: bool,
    state_file: Path | None = None,
) -> FaultController:
    """Add fault injection and `/admin/faults` to `app`; store the controller on state.

    Faults run as an app-wide dependency rather than a middleware: by the time a dependency
    runs, routing is done, so an injected error is counted under its real route template
    instead of "unmatched". FastAPI copies app-wide dependencies into each route when the
    route is declared, so call this before declaring any route.
    """
    controller = FaultController(state_file=state_file)
    app.state.faults = controller

    async def inject(request: Request) -> None:
        if not skip(request.url.path):
            await controller.before_request()

    app.router.dependencies.append(Depends(inject))
    if mount_admin:
        app.include_router(_admin_router(controller))
    return controller


def _admin_router(controller: FaultController) -> APIRouter:
    router = APIRouter(prefix=f"{ADMIN_PREFIX}/faults", include_in_schema=False)

    @router.get("")
    async def get_faults() -> FaultConfig:
        return controller.config

    @router.put("")
    async def put_faults(config: FaultConfig) -> FaultConfig:
        """Replace the whole config; fields left out go back to healthy."""
        await controller.apply(config)
        return controller.config

    @router.delete("", status_code=status.HTTP_204_NO_CONTENT)
    async def clear_faults() -> Response:
        await controller.apply(FaultConfig())
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return router
