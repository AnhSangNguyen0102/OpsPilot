"""Provider-neutral request/response types for the LLM layer."""

import hashlib
import json
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

Role = Literal["user", "model"]
# auto: the model may call tools or answer. none: it must answer, the tools stay declared.
ToolMode = Literal["auto", "none"]
ThinkingLevel = Literal["minimal", "low", "medium", "high"]


class LLMError(Exception):
    """Raised when an LLM call fails or returns nothing usable."""


class LLMTransientError(LLMError):
    """A failure worth retrying: overload (503), rate limit (429), timeout."""


class ToolSpec(BaseModel):
    """A function the model may call; `parameters` is the JSON schema of its arguments."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    parameters: dict[str, Any]


class FunctionCall(BaseModel):
    """A call the model asks for. Nothing has run yet."""

    model_config = ConfigDict(frozen=True)

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Provider's id of the call; its result must carry the same one.
    id: str | None = None
    # Opaque provider state (base64), sent back unchanged with the call.
    signature: str | None = None


class FunctionResult(BaseModel):
    """What a call returned, on its way back to the model."""

    model_config = ConfigDict(frozen=True)

    name: str
    payload: dict[str, Any]
    id: str | None = None


class Message(BaseModel):
    """One turn: text, calls the model asked for, or the results of those calls."""

    model_config = ConfigDict(frozen=True)

    role: Role
    text: str = ""
    calls: tuple[FunctionCall, ...] = ()
    results: tuple[FunctionResult, ...] = ()

    @model_validator(mode="after")
    def _not_empty(self) -> "Message":
        if not (self.text or self.calls or self.results):
            raise ValueError("a message needs text, calls or results")
        return self


class LLMRequest(BaseModel):
    """Everything that determines a model's answer; also the cache key input."""

    model_config = ConfigDict(frozen=True)

    model: str = Field(min_length=1)
    messages: tuple[Message, ...] = Field(min_length=1)
    system: str | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, gt=0)
    tools: tuple[ToolSpec, ...] = ()
    tool_mode: ToolMode = "auto"
    # JSON schema a text answer must follow. Callers still validate: providers only
    # promise the shape, not the rules a Pydantic model adds.
    response_schema: dict[str, Any] | None = None
    thinking_level: ThinkingLevel | None = None

    def cache_key(self, provider: str) -> str:
        """Stable SHA-256 over the provider name and every request field."""
        payload = {"provider": provider, **self.model_dump(mode="json")}
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class TokenUsage(BaseModel):
    """Token counts reported by the provider."""

    model_config = ConfigDict(frozen=True)

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    thinking_tokens: int = Field(default=0, ge=0)

    @property
    def billable_output_tokens(self) -> int:
        """Thinking tokens are billed at the output rate."""
        return self.output_tokens + self.thinking_tokens

    @property
    def total(self) -> int:
        return self.input_tokens + self.billable_output_tokens


class ProviderResponse(BaseModel):
    """What a provider returns for one call, before cost and caching."""

    model_config = ConfigDict(frozen=True)

    text: str
    usage: TokenUsage
    model_version: str | None = None
    calls: tuple[FunctionCall, ...] = ()


class LLMResponse(BaseModel):
    """What callers of LLMClient get back."""

    model_config = ConfigDict(frozen=True)

    text: str
    model: str
    usage: TokenUsage
    cost_usd: float | None
    cached: bool
    latency_ms: float
    cache_key: str
    calls: tuple[FunctionCall, ...] = ()


class LLMProvider(Protocol):
    """A concrete model API (Gemini, or a fake in tests)."""

    @property
    def name(self) -> str: ...

    def generate(self, request: LLMRequest, *, timeout_s: float | None = None) -> ProviderResponse:
        """Raise LLMTransientError for failures the client should retry."""
        ...
