"""LLMClient tests with a fake provider: no network, no real API key."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from opspilot.config import Settings
from opspilot.llm.cache import ResponseCache
from opspilot.llm.client import LLMClient, build_llm_client
from opspilot.llm.schemas import LLMError, LLMRequest, Message, ProviderResponse, TokenUsage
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

    def generate(self, request: LLMRequest) -> ProviderResponse:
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
