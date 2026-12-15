"""GeminiProvider tests with a fake SDK client: no network, no real API key."""

from typing import Any

import pytest
from google.genai import types

from opspilot.llm.gemini import GeminiProvider
from opspilot.llm.schemas import LLMError, LLMRequest, Message


class FakeModels:
    def __init__(self, response: types.GenerateContentResponse) -> None:
        self.response = response
        self.kwargs: dict[str, Any] = {}

    def generate_content(
        self,
        *,
        model: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
    ) -> types.GenerateContentResponse:
        self.kwargs = {"model": model, "contents": contents, "config": config}
        return self.response


class FakeGenaiClient:
    def __init__(self, response: types.GenerateContentResponse) -> None:
        self._models = FakeModels(response)

    @property
    def models(self) -> FakeModels:
        return self._models


def gemini_response(
    text: str | None,
    prompt_token_count: int | None = None,
    candidates_token_count: int | None = None,
    thoughts_token_count: int | None = None,
) -> types.GenerateContentResponse:
    parts = [types.Part(text=text)] if text is not None else []
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=parts),
                finish_reason=types.FinishReason.STOP if text else types.FinishReason.SAFETY,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt_token_count,
            candidates_token_count=candidates_token_count,
            thoughts_token_count=thoughts_token_count,
        ),
        model_version="gemini-3.8-flash-001",
    )


REQUEST = LLMRequest(
    model="gemini-3.8-flash",
    system="You are an SRE assistant.",
    messages=(
        Message(role="user", text="Alert: p95 latency high"),
        Message(role="model", text="Checking metrics."),
        Message(role="user", text="What is the root cause?"),
    ),
    temperature=0.0,
    max_output_tokens=256,
)


def test_maps_request_to_generate_content() -> None:
    client = FakeGenaiClient(gemini_response("redis latency"))

    GeminiProvider(client).generate(REQUEST)

    sent = client.models.kwargs
    assert sent["model"] == "gemini-3.8-flash"
    assert [(c.role, c.parts[0].text) for c in sent["contents"]] == [
        ("user", "Alert: p95 latency high"),
        ("model", "Checking metrics."),
        ("user", "What is the root cause?"),
    ]
    config = sent["config"]
    assert config.system_instruction == "You are an SRE assistant."
    assert config.temperature == 0.0
    assert config.max_output_tokens == 256


def test_maps_usage_including_thinking_tokens() -> None:
    client = FakeGenaiClient(
        gemini_response(
            "redis latency",
            prompt_token_count=120,
            candidates_token_count=30,
            thoughts_token_count=45,
        )
    )

    result = GeminiProvider(client).generate(REQUEST)

    assert result.text == "redis latency"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (120, 30)
    assert result.usage.thinking_tokens == 45
    assert result.usage.billable_output_tokens == 75
    assert result.model_version == "gemini-3.8-flash-001"


def test_missing_usage_counts_as_zero() -> None:
    result = GeminiProvider(FakeGenaiClient(gemini_response("ok"))).generate(REQUEST)

    assert result.usage.input_tokens == 0
    assert result.usage.billable_output_tokens == 0


def test_empty_response_raises_with_finish_reason() -> None:
    provider = GeminiProvider(FakeGenaiClient(gemini_response(None)))

    with pytest.raises(LLMError, match="SAFETY"):
        provider.generate(REQUEST)


def test_provider_name() -> None:
    assert GeminiProvider(FakeGenaiClient(gemini_response("ok"))).name == "gemini"
