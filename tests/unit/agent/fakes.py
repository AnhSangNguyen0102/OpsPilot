"""A scripted model for the agent loop."""

import json
from collections.abc import Callable
from typing import Any

from opspilot.llm.client import LLMClient
from opspilot.llm.retry import RetryPolicy
from opspilot.llm.schemas import FunctionCall, LLMRequest, ProviderResponse, TokenUsage
from opspilot.llm.usage import UsageLog, connect


def draft(tool_call_id: str = "T1", value: float | str = 13.0) -> dict[str, Any]:
    """A valid report of the model."""
    return {
        "analysis": "orders fails now while its dependencies are normal",
        "is_false_alarm": False,
        "hypotheses": [
            {
                "rank": 1,
                "category": "app_bug",
                "component": "orders",
                "root_cause": "orders raises an exception in its own handler",
                "confidence": 0.8,
                "evidence": [
                    {
                        "tool_call_id": tool_call_id,
                        "metric_or_field": "error_rate_pct",
                        "claimed_value": value,
                        "unit": "%",
                        "summary": "one request in eight fails",
                    }
                ],
            }
        ],
        "recommended_action": "rollback_deploy",
        "target_deployment": "orders",
        "action_params": {},
        "runbook_refs": [],
    }


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def answer(data: dict[str, Any] | str, tokens: int = 1_000) -> ProviderResponse:
    text = data if isinstance(data, str) else json.dumps(data)
    return ProviderResponse(text=text, usage=TokenUsage(input_tokens=tokens, output_tokens=100))


def tool_turn(
    n: int = 1, tokens: int = 1_000, name: str = "get_service_golden_signals"
) -> ProviderResponse:
    calls = tuple(
        FunctionCall(id=f"c{i}", name=name, arguments={"service": "orders"}) for i in range(n)
    )
    return ProviderResponse(
        text="", calls=calls, usage=TokenUsage(input_tokens=tokens, output_tokens=100)
    )


class ScriptedModel:
    """Plays the given turns, then repeats the last one. Each turn takes `seconds`."""

    def __init__(
        self,
        *turns: ProviderResponse | Exception,
        clock: Clock | None = None,
        seconds: float = 1.0,
        on_final: ProviderResponse | None = None,
    ) -> None:
        self._turns = list(turns)
        self._clock = clock
        self._seconds = seconds
        self._on_final = on_final
        self.requests: list[LLMRequest] = []
        self.timeouts: list[float | None] = []

    @property
    def name(self) -> str:
        return "fake"

    def generate(self, request: LLMRequest, *, timeout_s: float | None = None) -> ProviderResponse:
        self.requests.append(request)
        self.timeouts.append(timeout_s)
        if self._clock is not None:
            self._clock.t += self._seconds
        if request.tool_mode == "none" and self._on_final is not None:
            return self._on_final
        turn = self._turns.pop(0) if len(self._turns) > 1 else self._turns[0]
        if isinstance(turn, Exception):
            raise turn
        return turn


def client(model: ScriptedModel, timer: Callable[[], float] | None = None) -> LLMClient:
    return LLMClient(
        model,
        UsageLog(connect(":memory:")),
        timer=timer or (lambda: 0.0),
        retry=RetryPolicy(delays_s=(), sleep=lambda _: None),
    )
