"""Provider-neutral request/response types for the LLM layer."""

import hashlib
import json
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["user", "model"]


class LLMError(Exception):
    """Raised when an LLM call fails or returns nothing usable."""


class Message(BaseModel):
    """One turn of a conversation."""

    model_config = ConfigDict(frozen=True)

    role: Role
    text: str


class LLMRequest(BaseModel):
    """Everything that determines a model's answer; also the cache key input."""

    model_config = ConfigDict(frozen=True)

    model: str = Field(min_length=1)
    messages: tuple[Message, ...] = Field(min_length=1)
    system: str | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int | None = Field(default=None, gt=0)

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


class ProviderResponse(BaseModel):
    """What a provider returns for one call, before cost and caching."""

    model_config = ConfigDict(frozen=True)

    text: str
    usage: TokenUsage
    model_version: str | None = None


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


class LLMProvider(Protocol):
    """A concrete model API (Gemini, or a fake in tests)."""

    @property
    def name(self) -> str: ...

    def generate(self, request: LLMRequest) -> ProviderResponse: ...
