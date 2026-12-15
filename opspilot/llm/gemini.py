"""Gemini provider built on the google-genai SDK."""

from typing import Protocol

from google.genai import types

from opspilot.llm.schemas import LLMError, LLMRequest, ProviderResponse, TokenUsage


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


class GeminiProvider:
    """Maps LLMRequest to generate_content and the response back to ProviderResponse."""

    def __init__(self, client: GenaiClient) -> None:
        self._client = client

    @property
    def name(self) -> str:
        return "gemini"

    def generate(self, request: LLMRequest) -> ProviderResponse:
        contents = [
            types.Content(role=m.role, parts=[types.Part(text=m.text)]) for m in request.messages
        ]
        config = types.GenerateContentConfig(
            system_instruction=request.system,
            temperature=request.temperature,
            max_output_tokens=request.max_output_tokens,
        )
        response = self._client.models.generate_content(
            model=request.model, contents=contents, config=config
        )

        text = response.text
        if not text:
            reason = None
            if response.candidates:
                reason = response.candidates[0].finish_reason
            raise LLMError(f"Gemini returned no text (finish_reason={reason})")

        meta = response.usage_metadata
        usage = TokenUsage(
            input_tokens=(meta.prompt_token_count or 0) if meta else 0,
            output_tokens=(meta.candidates_token_count or 0) if meta else 0,
            thinking_tokens=(meta.thoughts_token_count or 0) if meta else 0,
        )
        return ProviderResponse(text=text, usage=usage, model_version=response.model_version)
