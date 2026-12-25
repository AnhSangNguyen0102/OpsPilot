"""GeminiProvider tests with a fake SDK client: no network, no real API key."""

from typing import Any

import httpx
import pytest
from google.genai import errors, types

from opspilot.llm.gemini import GeminiProvider
from opspilot.llm.schemas import (
    FunctionCall,
    FunctionResult,
    LLMError,
    LLMRequest,
    LLMTransientError,
    Message,
    ToolSpec,
)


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


TOOL_REQUEST = LLMRequest(
    model="gemini-helium",
    messages=(
        Message(role="user", text="Alert"),
        Message(
            role="model",
            calls=(
                FunctionCall(id="a", name="get_k8s_events", signature="c2ln"),
                FunctionCall(id="b", name="get_recent_deploys", arguments={"window_min": 60}),
            ),
        ),
        Message(
            role="user",
            results=(
                FunctionResult(id="a", name="get_k8s_events", payload={"total": 0}),
                FunctionResult(id="b", name="get_recent_deploys", payload={"rollouts": []}),
            ),
        ),
    ),
    tools=(ToolSpec(name="get_k8s_events", description="events", parameters={"type": "object"}),),
    response_schema={"type": "object"},
    thinking_level="low",
)


def test_maps_tools_schema_and_history() -> None:
    client = FakeGenaiClient(gemini_response("{}"))

    GeminiProvider(client).generate(TOOL_REQUEST, timeout_s=3.0)

    config = client.models.kwargs["config"]
    [declaration] = config.tools[0].function_declarations
    assert declaration.name == "get_k8s_events"
    assert declaration.parameters_json_schema == {"type": "object"}
    assert config.tool_config.function_calling_config.mode == "AUTO"
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == {"type": "object"}
    assert config.thinking_config.thinking_level == "LOW"
    assert config.http_options.timeout == 10_000  # the API refuses shorter deadlines
    _, model_turn, results = client.models.kwargs["contents"]
    first, second = model_turn.parts
    assert (first.function_call.id, first.thought_signature) == ("a", b"sig")
    assert second.function_call.args == {"window_min": 60}
    assert second.thought_signature is None
    assert [p.function_response.id for p in results.parts] == ["a", "b"]
    assert results.parts[0].function_response.response == {"total": 0}


def test_tool_mode_none_forbids_calls() -> None:
    client = FakeGenaiClient(gemini_response("{}"))

    GeminiProvider(client).generate(TOOL_REQUEST.model_copy(update={"tool_mode": "none"}))

    config = client.models.kwargs["config"]
    assert config.tools
    assert config.tool_config.function_calling_config.mode == "NONE"


def test_reads_function_calls_and_skips_thoughts() -> None:
    response = gemini_response("ignored")
    response.candidates[0].content.parts = [  # type: ignore[index, union-attr]
        types.Part(text="let me think", thought=True),
        types.Part(
            function_call=types.FunctionCall(id="a", name="get_k8s_events", args={"x": 1}),
            thought_signature=b"sig",
        ),
    ]

    result = GeminiProvider(FakeGenaiClient(response)).generate(REQUEST)

    assert result.text == ""
    [call] = result.calls
    assert (call.id, call.name, call.arguments) == ("a", "get_k8s_events", {"x": 1})
    assert call.signature == "c2ln"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (errors.ServerError(503, {"error": {"message": "high demand"}}), LLMTransientError),
        (errors.ClientError(429, {"error": {"message": "quota"}}), LLMTransientError),
        (httpx.ReadTimeout("slow"), LLMTransientError),
        (errors.ClientError(400, {"error": {"message": "bad schema"}}), errors.ClientError),
    ],
)
def test_only_overload_and_timeouts_are_transient(
    error: Exception, expected: type[Exception]
) -> None:
    client = FakeGenaiClient(gemini_response("ok"))

    def fail(**_: Any) -> types.GenerateContentResponse:
        raise error

    client.models.generate_content = fail  # type: ignore[method-assign]

    with pytest.raises(expected):
        GeminiProvider(client).generate(REQUEST)
