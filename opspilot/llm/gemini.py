"""Gemini provider built on the google-genai SDK."""

import base64
from typing import Protocol

import httpx
from google.genai import errors, types

from opspilot.llm.schemas import (
    FunctionCall,
    LLMError,
    LLMRequest,
    LLMTransientError,
    Message,
    ProviderResponse,
    TokenUsage,
)

# Overload, rate limit and gateway failures; anything else (400, 403, 404) is our mistake.
TRANSIENT_CODES = frozenset({408, 429, 500, 502, 503, 504})
# The API refuses deadlines shorter than this.
MIN_TIMEOUT_S = 10.0


class _Models(Protocol):
    def generate_content(
        self,
        *,
        model: str,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
    ) -> types.GenerateContentResponse: ...


class GenaiClient(Protocol):
    """The part of google.genai.Client this provider uses (lets tests pass a fake)."""

    @property
    def models(self) -> _Models: ...


def _content(message: Message) -> types.Content:
    parts = []
    if message.text:
        parts.append(types.Part(text=message.text))
    for call in message.calls:
        signature = base64.b64decode(call.signature) if call.signature else None
        parts.append(
            types.Part(
                function_call=types.FunctionCall(id=call.id, name=call.name, args=call.arguments),
                thought_signature=signature,
            )
        )
    for result in message.results:
        parts.append(
            types.Part(
                function_response=types.FunctionResponse(
                    id=result.id, name=result.name, response=result.payload
                )
            )
        )
    return types.Content(role=message.role, parts=parts)


def _config(request: LLMRequest, timeout_s: float | None) -> types.GenerateContentConfig:
    config = types.GenerateContentConfig(
        system_instruction=request.system,
        temperature=request.temperature,
        max_output_tokens=request.max_output_tokens,
    )
    if request.tools:
        config.tools = [
            types.Tool(
                function_declarations=[
                    types.FunctionDeclaration(
                        name=t.name, description=t.description, parameters_json_schema=t.parameters
                    )
                    for t in request.tools
                ]
            )
        ]
        mode = (
            types.FunctionCallingConfigMode.AUTO
            if request.tool_mode == "auto"
            else types.FunctionCallingConfigMode.NONE
        )
        config.tool_config = types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode=mode)
        )
    if request.response_schema is not None:
        config.response_mime_type = "application/json"
        config.response_json_schema = request.response_schema
    if request.thinking_level is not None:
        config.thinking_config = types.ThinkingConfig(
            thinking_level=types.ThinkingLevel(request.thinking_level.upper())
        )
    if timeout_s is not None:
        config.http_options = types.HttpOptions(timeout=int(max(timeout_s, MIN_TIMEOUT_S) * 1000))
    return config


def _call(part: types.Part) -> FunctionCall | None:
    call = part.function_call
    if call is None or not call.name:
        return None
    signature = part.thought_signature
    return FunctionCall(
        id=call.id,
        name=call.name,
        arguments=call.args or {},
        signature=base64.b64encode(signature).decode("ascii") if signature else None,
    )


class GeminiProvider:
    """Maps LLMRequest to generate_content and the response back to ProviderResponse."""

    def __init__(self, client: GenaiClient) -> None:
        self._client = client

    @property
    def name(self) -> str:
        return "gemini"

    def generate(self, request: LLMRequest, *, timeout_s: float | None = None) -> ProviderResponse:
        try:
            response = self._client.models.generate_content(
                model=request.model,
                contents=[_content(m) for m in request.messages],
                config=_config(request, timeout_s),
            )
        except errors.APIError as exc:
            if exc.code in TRANSIENT_CODES:
                raise LLMTransientError(str(exc)) from exc
            raise
        except httpx.TransportError as exc:  # timeouts included
            raise LLMTransientError(f"{type(exc).__name__}: {exc}") from exc

        candidate = response.candidates[0] if response.candidates else None
        parts = (candidate.content.parts if candidate and candidate.content else None) or []
        text = "".join(p.text for p in parts if p.text and not p.thought)
        calls = tuple(call for p in parts if (call := _call(p)) is not None)
        if not text and not calls:
            reason = candidate.finish_reason if candidate else None
            message = f"Gemini returned no text and no calls (finish_reason={reason})"
            if reason == types.FinishReason.MALFORMED_FUNCTION_CALL:
                raise LLMTransientError(message)
            raise LLMError(message)

        meta = response.usage_metadata
        usage = TokenUsage(
            input_tokens=(meta.prompt_token_count or 0) if meta else 0,
            output_tokens=(meta.candidates_token_count or 0) if meta else 0,
            thinking_tokens=(meta.thoughts_token_count or 0) if meta else 0,
        )
        return ProviderResponse(
            text=text, usage=usage, model_version=response.model_version, calls=calls
        )
