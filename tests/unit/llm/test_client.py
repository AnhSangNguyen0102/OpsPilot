"""LLMClient tests with a fake provider: no network, no real API key."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from opspilot.config import Settings
from opspilot.llm.cache import ResponseCache
from opspilot.llm.client import LLMClient, build_llm_client
from opspilot.llm.retry import RetryPolicy
from opspilot.llm.schemas import (
    FunctionCall,
    LLMError,
    LLMRequest,
    LLMTransientError,
    Message,
    ProviderResponse,
    TokenUsage,
)
from opspilot.llm.usage import ModelPrice, UsageLog, connect

FIXED_NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
PRICES = {"fake-model": ModelPrice(input_per_mtok=1.0, output_per_mtok=10.0)}


class FakeProvider:
    def __init__(self, response: ProviderResponse | None = None, error: Exception | None = None):
        self.calls: list[LLMRequest] = []
        self._response = response or ProviderResponse(
            text="root cause: redis latency",
            usage=TokenUsage(input_tokens=1_000, output_tokens=200, thinking_tokens=50),
        )
        self._error = error

    @property
    def name(self) -> str:
        return "fake"

    def generate(self, request: LLMRequest, *, timeout_s: float | None = None) -> ProviderResponse:
        self.calls.append(request)
        if self._error is not None:
            raise self._error
        return self._response


class StepTimer:
    """Each call advances 0.25 s, so one provider call measures 250 ms."""

    def __init__(self) -> None:
        self._t = 0.0

    def __call__(self) -> float:
        self._t += 0.25
        return self._t


@pytest.fixture
def conn() -> Iterator[sqlite3.Connection]:
    c = connect(":memory:")
    yield c
    c.close()


def make_client(
    conn: sqlite3.Connection, provider: FakeProvider, *, with_cache: bool = True
) -> tuple[LLMClient, UsageLog, ResponseCache]:
    log = UsageLog(conn)
    cache = ResponseCache(conn)
    client = LLMClient(
        provider=provider,
        usage_log=log,
        cache=cache if with_cache else None,
        prices=PRICES,
        clock=lambda: FIXED_NOW,
        timer=StepTimer(),
    )
    return client, log, cache


def request(text: str = "Why is p95 latency high?", **kwargs: object) -> LLMRequest:
    return LLMRequest.model_validate(
        {"model": "fake-model", "messages": [{"role": "user", "text": text}], **kwargs}
    )


def test_call_logs_tokens_cost_and_latency(conn: sqlite3.Connection) -> None:
    client, log, _ = make_client(conn, FakeProvider())

    response = client.generate(request())

    assert response.text == "root cause: redis latency"
    assert response.cached is False
    # 1000 * $1/M + (200 + 50 thinking) * $10/M
    assert response.cost_usd == pytest.approx(0.0035)
    assert response.latency_ms == pytest.approx(250.0)

    [rec] = log.records()
    assert rec.timestamp == FIXED_NOW
    assert (rec.provider, rec.model, rec.status, rec.cached) == ("fake", "fake-model", "ok", False)
    assert (rec.input_tokens, rec.output_tokens, rec.thinking_tokens) == (1_000, 200, 50)
    assert rec.cost_usd == pytest.approx(0.0035)
    assert rec.latency_ms == pytest.approx(250.0)
    assert rec.cache_key == response.cache_key
    assert log.total_cost_usd() == pytest.approx(0.0035)


def test_identical_request_hits_cache_without_calling_provider(conn: sqlite3.Connection) -> None:
    provider = FakeProvider()
    client, log, cache = make_client(conn, provider)

    first = client.generate(request())
    second = client.generate(request())

    assert len(provider.calls) == 1
    assert len(cache) == 1
    assert second.cached is True
    assert second.text == first.text
    assert second.cost_usd == 0.0
    assert [r.cached for r in log.records()] == [False, True]
    assert log.total_cost_usd() == pytest.approx(0.0035)


@pytest.mark.parametrize(
    "changed",
    [
        {"text": "Why is the error rate high?"},
        {"temperature": 0.7},
        {"system": "You are an SRE."},
        {"max_output_tokens": 64},
    ],
)
def test_any_request_change_misses_cache(
    conn: sqlite3.Connection, changed: dict[str, object]
) -> None:
    provider = FakeProvider()
    client, _, _ = make_client(conn, provider)

    client.generate(request())
    text = str(changed.pop("text", "Why is p95 latency high?"))
    client.generate(request(text, **changed))

    assert len(provider.calls) == 2


def test_use_cache_false_always_calls_provider(conn: sqlite3.Connection) -> None:
    provider = FakeProvider()
    client, _, _ = make_client(conn, provider)

    client.generate(request())
    response = client.generate(request(), use_cache=False)

    assert len(provider.calls) == 2
    assert response.cached is False


def test_client_without_cache_still_logs(conn: sqlite3.Connection) -> None:
    provider = FakeProvider()
    client, log, cache = make_client(conn, provider, with_cache=False)

    client.generate(request())
    client.generate(request())

    assert len(provider.calls) == 2
    assert len(cache) == 0
    assert len(log.records()) == 2


def test_provider_error_is_logged_and_wrapped(conn: sqlite3.Connection) -> None:
    provider = FakeProvider(error=TimeoutError("deadline exceeded"))
    client, log, cache = make_client(conn, provider)

    with pytest.raises(LLMError, match="deadline exceeded"):
        client.generate(request())

    [rec] = log.records()
    assert rec.status == "error"
    assert rec.error == "TimeoutError: deadline exceeded"
    assert rec.cost_usd is None
    assert rec.latency_ms == pytest.approx(250.0)
    assert len(cache) == 0


def test_unknown_model_price_gives_none_cost(conn: sqlite3.Connection) -> None:
    client, log, _ = make_client(conn, FakeProvider())

    response = client.generate(
        LLMRequest(model="unpriced-model", messages=(Message(role="user", text="hi"),))
    )

    assert response.cost_usd is None
    assert log.records()[0].cost_usd is None
    assert log.total_cost_usd() == 0.0


def test_log_never_stores_prompt_text(conn: sqlite3.Connection) -> None:
    client, _, _ = make_client(conn, FakeProvider())

    client.generate(request("secret-ish prompt content"))

    dump = "\n".join(conn.iterdump())
    log_rows = [line for line in dump.splitlines() if "llm_calls" in line]
    assert not any("secret-ish" in line for line in log_rows)


def test_cache_key_is_stable_and_provider_specific() -> None:
    req = request()
    assert req.cache_key("fake") == request().cache_key("fake")
    assert req.cache_key("fake") != req.cache_key("gemini")
    assert len(req.cache_key("fake")) == 64


def test_build_llm_client_requires_api_key() -> None:
    settings = Settings(_env_file=None, GEMINI_API_KEY=None)  # type: ignore[call-arg]
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        build_llm_client(settings)


def test_build_llm_client_wires_gemini_without_network(tmp_path: Path) -> None:
    db = tmp_path / "data" / "llm.sqlite3"
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, GEMINI_API_KEY=SecretStr("test-key-not-real"), LLM_DB_PATH=str(db)
    )

    client = build_llm_client(settings)

    assert isinstance(client, LLMClient)
    assert db.exists()


class FlakyProvider(FakeProvider):
    """Fails with the given errors first, then answers."""

    def __init__(self, *errors: Exception, response: ProviderResponse | None = None) -> None:
        super().__init__(response)
        self._errors = list(errors)
        self.timeouts: list[float | None] = []

    def generate(self, request: LLMRequest, *, timeout_s: float | None = None) -> ProviderResponse:
        self.calls.append(request)
        self.timeouts.append(timeout_s)
        if self._errors:
            raise self._errors.pop(0)
        return self._response


def retrying_client(
    conn: sqlite3.Connection, provider: FakeProvider, sleeps: list[float]
) -> tuple[LLMClient, UsageLog]:
    log = UsageLog(conn)
    client = LLMClient(
        provider,
        log,
        cache=ResponseCache(conn),
        prices=PRICES,
        clock=lambda: FIXED_NOW,
        timer=StepTimer(),
        retry=RetryPolicy(sleep=sleeps.append),
    )
    return client, log


def test_overload_is_retried_and_every_attempt_logged(conn: sqlite3.Connection) -> None:
    sleeps: list[float] = []
    provider = FlakyProvider(LLMTransientError("503"), LLMTransientError("503"))
    client, log = retrying_client(conn, provider, sleeps)

    response = client.generate(request())

    assert response.text == "root cause: redis latency"
    assert sleeps == [1.0, 3.0]
    assert [r.status for r in log.records()] == ["error", "error", "ok"]


def test_retries_are_bounded(conn: sqlite3.Connection) -> None:
    provider = FlakyProvider(*[LLMTransientError("503")] * 5)
    client, _ = retrying_client(conn, provider, [])

    with pytest.raises(LLMError, match="503"):
        client.generate(request())

    assert len(provider.calls) == 3


def test_other_errors_are_not_retried(conn: sqlite3.Connection) -> None:
    provider = FlakyProvider(ValueError("bad request"))
    client, _ = retrying_client(conn, provider, [])

    with pytest.raises(LLMError, match="bad request"):
        client.generate(request())

    assert len(provider.calls) == 1


def test_no_retry_without_time_for_another_attempt(conn: sqlite3.Connection) -> None:
    provider = FlakyProvider(LLMTransientError("503"))
    client, _ = retrying_client(conn, provider, [])

    with pytest.raises(LLMError):
        client.generate(request(), timeout_s=11.0)  # 1 s pause leaves less than 10 s

    assert len(provider.calls) == 1


def test_one_attempt_cannot_use_up_the_whole_budget(conn: sqlite3.Connection) -> None:
    provider = FlakyProvider()
    client, _ = retrying_client(conn, provider, [])

    client.generate(request(), timeout_s=60.0)
    client.generate(request("other"), timeout_s=12.0)

    # The first attempt is capped; StepTimer has moved 0.25 s when the second one starts.
    assert provider.timeouts == [15.0, 11.75]


CALL = FunctionCall(id="c1", name="get_k8s_events", arguments={"window_min": 30}, signature="c2ln")
TOOL = {"name": "get_k8s_events", "description": "events", "parameters": {"type": "object"}}


def test_tool_calls_survive_the_cache(conn: sqlite3.Connection) -> None:
    """Task 4.0: function calls go through the cache and the usage log like text."""
    provider = FakeProvider(
        ProviderResponse(text="", calls=(CALL,), usage=TokenUsage(input_tokens=500))
    )
    client, log, _ = make_client(conn, provider)

    first = client.generate(request(tools=[TOOL]))
    second = client.generate(request(tools=[TOOL]))

    assert first.calls == second.calls == (CALL,)
    assert second.cached is True
    assert [r.input_tokens for r in log.records()] == [500, 500]


@pytest.mark.parametrize(
    "changed",
    [
        {"tools": [TOOL]},
        {"tool_mode": "none"},
        {"response_schema": {"type": "object"}},
        {"thinking_level": "low"},
    ],
)
def test_tools_and_schema_are_part_of_the_cache_key(changed: dict[str, object]) -> None:
    assert request(**changed).cache_key("fake") != request().cache_key("fake")


def test_an_empty_message_is_refused() -> None:
    with pytest.raises(ValidationError, match="needs text, calls or results"):
        Message(role="user")
