"""Retry a provider call on overload, rate limit or timeout, within a time budget."""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from opspilot.llm.schemas import LLMError, LLMTransientError

MAX_ERROR_CHARS = 500


@dataclass(frozen=True)
class RetryPolicy:
    # Seconds before the second, third... attempt.
    delays_s: Sequence[float] = (1.0, 3.0)
    # A loaded model sometimes hangs for a minute while the next request answers in three
    # seconds: give up on one attempt early enough to try again.
    attempt_timeout_s: float = 15.0
    # No attempt is started with less time than this (Gemini refuses shorter deadlines).
    min_attempt_s: float = 10.0
    sleep: Callable[[float], None] = time.sleep


def call_with_retries[T](
    call: Callable[[float], T],
    *,
    name: str,
    policy: RetryPolicy,
    timer: Callable[[], float],
    on_error: Callable[[str, float], None],
    timeout_s: float | None = None,
) -> tuple[T, float]:
    """Return the result and the latency (ms) of the attempt that produced it.

    `call` gets the seconds it may take. `on_error` gets the message and latency of every
    failed attempt. `timeout_s` bounds all attempts and pauses together.
    """
    began = timer()
    delays = [*policy.delays_s, None]
    for delay in delays:
        start = timer()
        left = float("inf") if timeout_s is None else timeout_s - (start - began)
        try:
            result = call(min(left, policy.attempt_timeout_s))
            return result, (timer() - start) * 1000
        except Exception as exc:
            end = timer()
            message = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
            on_error(message, (end - start) * 1000)
            out_of_time = (
                timeout_s is not None
                and timeout_s - (end - began) - (delay or 0) < policy.min_attempt_s
            )
            if delay is None or out_of_time or not isinstance(exc, LLMTransientError):
                raise LLMError(f"{name} call failed: {message}") from exc
        policy.sleep(delay)
    raise AssertionError("unreachable: the last attempt returns or raises")
