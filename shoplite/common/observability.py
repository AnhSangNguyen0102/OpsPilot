"""Metrics, JSON logging and request-id propagation shared by every ShopLite service."""

import logging
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import structlog
from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from structlog.typing import EventDict, Processor, WrappedLogger

from shoplite.common.dependencies import TrackedTransport
from shoplite.common.faults import ADMIN_PREFIX, install_faults

REQUEST_ID_HEADER = "X-Request-ID"

# Probes, scrapes and admin calls are not user traffic; counting them would skew RPS and
# latency. Faults are not applied to them either.
UNOBSERVED_PATHS = frozenset({"/metrics", "/healthz"})


def is_unobserved(path: str) -> bool:
    return path in UNOBSERVED_PATHS or path.startswith(ADMIN_PREFIX)


# Module level because prometheus_client registers each metric once per process.
# Names match the PromQL templates of get_service_golden_signals (plan section 3.5).
REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests handled, by route template and status code.",
    ["service", "method", "route", "status"],
)
LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds, by route template.",
    ["service", "method", "route"],
    # 0.8 s matches the p95 alert threshold (task 2.5).
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.8, 1.0, 2.5, 5.0, 10.0),
)
IN_PROGRESS = Gauge(
    "http_requests_in_progress",
    "HTTP requests currently being handled.",
    ["service", "method"],
)

log = structlog.get_logger()


def _add_service(service: str) -> Processor:
    def processor(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
        event_dict["service"] = service
        return event_dict

    return processor


def configure_logging(service: str, level: str = "INFO") -> None:
    """Send structlog and stdlib logs (uvicorn included) to stdout as one JSON object per line."""
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _add_service(service),
    ]
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.dict_tracebacks,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    # The middleware below writes its own access line, in JSON and with the request id.
    logging.getLogger("uvicorn.access").disabled = True


def current_request_id() -> str | None:
    request_id: str | None = structlog.contextvars.get_contextvars().get("request_id")
    return request_id


async def propagate_request_id(request: httpx.Request) -> None:
    """httpx request hook: forward the current request id to the downstream service."""
    request_id = current_request_id()
    if request_id is not None:
        request.headers[REQUEST_ID_HEADER] = request_id


def make_client(base_url: str, timeout_s: float, service: str, target: str) -> httpx.AsyncClient:
    """HTTP client for calls from `service` to `target`.

    It carries the request id along and records each call in the dependency metrics.
    """
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout_s,
        event_hooks={"request": [propagate_request_id]},
        transport=TrackedTransport(service, target, httpx.AsyncHTTPTransport()),
    )


def _route_template(request: Request) -> str:
    # FastAPI puts the matched route in the scope. Using its template ("/orders/{order_id}")
    # instead of the raw path keeps label cardinality bounded.
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


def instrument(
    app: FastAPI,
    service: str,
    log_level: str = "INFO",
    faults_enabled: bool = False,
    faults_state_file: Path | None = None,
) -> None:
    """Add /metrics, JSON logs, the request-id / metrics middleware and fault injection.

    Call before declaring the service's routes (see `install_faults`). The fault controller
    always exists on `app.state.faults`; `/admin/faults` is mounted only if `faults_enabled`.
    """
    configure_logging(service, log_level)
    install_faults(app, is_unobserved, mount_admin=faults_enabled, state_file=faults_state_file)

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if is_unobserved(request.url.path):
            return await call_next(request)

        request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        method = request.method
        in_progress = IN_PROGRESS.labels(service, method)
        in_progress.inc()
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # Answer here instead of re-raising: uvicorn would log the traceback a second
            # time and drop the keep-alive connection.
            log.exception("unhandled exception")
            response = PlainTextResponse("Internal Server Error", status_code=500)
        finally:
            in_progress.dec()
        elapsed = time.perf_counter() - start
        status = response.status_code
        response.headers[REQUEST_ID_HEADER] = request_id
        route = _route_template(request)
        REQUESTS.labels(service, method, route, str(status)).inc()
        LATENCY.labels(service, method, route).observe(elapsed)
        level = logging.ERROR if status >= 500 else logging.INFO
        log.log(
            level,
            "request",
            method=method,
            route=route,
            status=status,
            duration_ms=round(elapsed * 1000, 1),
        )
        structlog.contextvars.clear_contextvars()
        return response
