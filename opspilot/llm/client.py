"""LLMClient: the single entry point for model calls.

Every call goes through the cache and is written to the usage log with token
counts, estimated cost and latency, whether it succeeds, fails or hits the cache.
Overloads and rate limits are retried with a growing delay; each attempt is logged.
"""

import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from opspilot.config import Settings
from opspilot.llm.cache import ResponseCache
from opspilot.llm.retry import RetryPolicy, call_with_retries
from opspilot.llm.schemas import (
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    TokenUsage,
)
from opspilot.llm.usage import (
    DEFAULT_PRICES,
    ModelPrice,
    Status,
    UsageLog,
    UsageRecord,
    connect,
)
from opspilot.llm.usage import estimate_cost as _estimate_cost

Clock = Callable[[], datetime]
Timer = Callable[[], float]


class LLMClient:
    def __init__(
        self,
        provider: LLMProvider,
        usage_log: UsageLog,
        cache: ResponseCache | None = None,
        prices: Mapping[str, ModelPrice] = DEFAULT_PRICES,
        clock: Clock | None = None,
        timer: Timer = time.perf_counter,
        retry: RetryPolicy | None = None,
    ) -> None:
        self._provider = provider
        self._usage_log = usage_log
        self._cache = cache
        self._prices = prices
        # Wall-clock time for log timestamps only; injected so tests are deterministic.
        self._clock: Clock = clock or (lambda: datetime.now(UTC))
        self._timer = timer
        self._retry = retry or RetryPolicy()

    def generate(
        self, request: LLMRequest, *, use_cache: bool = True, timeout_s: float | None = None
    ) -> LLMResponse:
        """Answer from the cache or the provider.

        `timeout_s` bounds the whole call, retries included. It is not part of the cache key.
        """
        key = request.cache_key(self._provider.name)

        if use_cache and self._cache is not None:
            hit = self._cache.get(key)
            if hit is not None:
                self._log(request, key, cached=True, status="ok", usage=hit.usage, cost=0.0)
                return LLMResponse(
                    text=hit.text,
                    model=request.model,
                    usage=hit.usage,
                    cost_usd=0.0,
                    cached=True,
                    latency_ms=0.0,
                    cache_key=key,
                    calls=hit.calls,
                )

        def on_error(message: str, latency_ms: float) -> None:
            self._log(
                request, key, cached=False, status="error", latency_ms=latency_ms, error=message
            )

        result, latency_ms = call_with_retries(
            lambda seconds: self._provider.generate(request, timeout_s=seconds),
            name=self._provider.name,
            policy=self._retry,
            timer=self._timer,
            on_error=on_error,
            timeout_s=timeout_s,
        )

        cost = _estimate_cost(request.model, result.usage, self._prices)
        if self._cache is not None:
            self._cache.put(key, request.model, result, self._clock())
        self._log(
            request,
            key,
            cached=False,
            status="ok",
            usage=result.usage,
            cost=cost,
            latency_ms=latency_ms,
        )
        return LLMResponse(
            text=result.text,
            model=request.model,
            usage=result.usage,
            cost_usd=cost,
            cached=False,
            latency_ms=latency_ms,
            cache_key=key,
            calls=result.calls,
        )

    def _log(
        self,
        request: LLMRequest,
        key: str,
        *,
        cached: bool,
        status: Status,
        usage: TokenUsage | None = None,
        cost: float | None = None,
        latency_ms: float = 0.0,
        error: str | None = None,
    ) -> None:
        usage = usage or TokenUsage()
        self._usage_log.record(
            UsageRecord(
                timestamp=self._clock(),
                provider=self._provider.name,
                model=request.model,
                cache_key=key,
                cached=cached,
                status=status,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                thinking_tokens=usage.thinking_tokens,
                cost_usd=cost,
                latency_ms=latency_ms,
                error=error,
            )
        )


def build_llm_client(settings: Settings) -> LLMClient:
    """Wire the real Gemini provider, cache and usage log from settings."""
    if settings.GEMINI_API_KEY is None:
        raise LLMError("GEMINI_API_KEY is not set")

    from google import genai  # imported here so tests never need network setup

    from opspilot.llm.gemini import GeminiProvider

    conn = connect(settings.LLM_DB_PATH)
    return LLMClient(
        provider=GeminiProvider(genai.Client(api_key=settings.GEMINI_API_KEY.get_secret_value())),
        usage_log=UsageLog(conn),
        cache=ResponseCache(conn) if settings.LLM_CACHE_ENABLED else None,
    )
