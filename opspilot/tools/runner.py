"""Run a tool for an incident and keep a trace of the call (task 3.4).

Every call, failed ones included, becomes a row of `tool_calls`: id, tool name, arguments,
status, the exact payload the model was shown, timing. The evidence verifier (task 4.3)
looks a report's numbers up in these rows by `tool_call_id`.

A failing tool does not stop the investigation: the error goes back to the model as data
(status "error" or "timeout") so it can fix its arguments or try another source.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy.orm import Session

from opspilot.backends.base import BackendError, BackendTimeout
from opspilot.db.models import ToolCall, new_id
from opspilot.tools.base import JsonObject, Tool, ToolContext, ToolInputError
from opspilot.tools.registry import REGISTRY

log = logging.getLogger(__name__)

Status = Literal["ok", "error", "timeout"]


@dataclass(frozen=True)
class ToolResult:
    tool_call_id: str
    name: str
    status: Status
    payload: JsonObject  # what the model is shown


def _validation_message(exc: ValidationError) -> str:
    problems = [
        f"{'.'.join(str(p) for p in err['loc']) or 'arguments'}: {err['msg']}"
        for err in exc.errors(include_url=False)
    ]
    return "invalid arguments: " + "; ".join(problems)


class ToolRunner:
    def __init__(
        self,
        ctx: ToolContext,
        session: Session,
        incident_id: str,
        timeout_s: float = 15.0,
        registry: dict[str, Tool] | None = None,
    ) -> None:
        self._ctx = ctx
        self._session = session
        self._incident_id = incident_id
        self._timeout_s = timeout_s
        self._registry = REGISTRY if registry is None else registry
        # A timed-out call keeps its thread until the backend gives up (its own HTTP
        # timeout); spare workers keep the next calls from queueing behind it.
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tool")

    def __enter__(self) -> "ToolRunner":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def call(
        self, name: str, arguments: dict[str, Any], *, timeout_s: float | None = None
    ) -> ToolResult:
        """`timeout_s` can only shorten the runner's own timeout."""
        limit = self._timeout_s if timeout_s is None else min(timeout_s, self._timeout_s)
        call_id = new_id("tc", 10)
        # Wall-clock time of the call, for the audit trail only. Tools read the backend's
        # clock, which is frozen at the alert during replay.
        started_at = datetime.now(UTC)
        start = time.perf_counter()
        status, payload, error = self._execute(name, arguments, limit)
        duration_ms = (time.perf_counter() - start) * 1000

        self._session.add(
            ToolCall(
                id=call_id,
                incident_id=self._incident_id,
                name=name,
                arguments=arguments,
                status=status,
                result=payload,
                error=error,
                started_at=started_at,
                duration_ms=round(duration_ms, 1),
            )
        )
        self._session.commit()
        log.info("tool %s %s -> %s in %.0f ms", call_id, name, status, duration_ms)
        return ToolResult(call_id, name, status, payload)

    def _execute(
        self, name: str, arguments: dict[str, Any], timeout_s: float
    ) -> tuple[Status, JsonObject, str | None]:
        tool = self._registry.get(name)
        if tool is None:
            message = f"unknown tool {name!r}; available: {', '.join(self._registry)}"
            return "error", {"error": message}, message
        try:
            args = tool.args.model_validate(arguments)
        except ValidationError as exc:
            message = _validation_message(exc)
            return "error", {"error": message}, message

        future = self._pool.submit(tool.run, self._ctx, args)
        try:
            return "ok", future.result(timeout=timeout_s), None
        except (FutureTimeout, BackendTimeout) as exc:
            detail = str(exc) or f"no result within {timeout_s:.3g} s"
            message = f"{name} timed out: {detail}"
            return "timeout", {"error": message}, message
        except (ToolInputError, BackendError) as exc:
            return "error", {"error": str(exc)}, str(exc)
        except Exception as exc:
            log.exception("tool %s failed", name)
            message = f"{name} failed: {type(exc).__name__}: {exc}"
            return "error", {"error": message}, message
