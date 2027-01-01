"""The investigation loop (task 4.1, ADR 0002): model, tools, model, ... report.

Three hard limits per incident: tool calls, seconds, tokens (input and output of every
model call added up). The loop stops asking for data while there is still room for one more
model call, and spends that call on the best report the data supports.

The model sees tool calls as T1, T2...: short to copy, and the same on every replay, which
keeps the LLM cache usable (database ids are random). The report gets the real ids back.
"""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from opspilot.agent.prompts import (
    STOP_NOTICE,
    AlertBrief,
    alert_message,
    repair_message,
    system_prompt,
)
from opspilot.agent.schema import IncidentReport, ReportDraft, ReportError, parse_draft
from opspilot.agent.schema import report_schema as _report_schema
from opspilot.agent.toolsets import PARAMETERISED, Toolset
from opspilot.llm.client import LLMClient
from opspilot.llm.schemas import (
    FunctionResult,
    LLMError,
    LLMRequest,
    LLMResponse,
    Message,
    ThinkingLevel,
    ToolSpec,
)
from opspilot.tools.base import JsonObject
from opspilot.tools.catalog import Catalog
from opspilot.tools.runner import ToolRunner

log = logging.getLogger(__name__)

StopReason = Literal["completed", "tool_limit", "time_limit", "token_limit", "llm_error"]

MAX_REPAIRS = 2
# Room kept for the final answer.
FINAL_SECONDS = 20.0
MIN_CALL_SECONDS = 10.0
FINAL_OUTPUT_TOKENS = 1_500
# Planning figures for a turn that calls tools: its output, and the results it brings in.
TURN_OUTPUT_TOKENS = 800
TURN_RESULT_TOKENS = 2_500
# JSON with numbers and ids tokenises at about three characters per token.
CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class Limits:
    max_tool_calls: int = 12
    max_seconds: float = 60.0
    max_tokens: int = 25_000


@dataclass(frozen=True)
class LoopResult:
    report: IncidentReport
    stop_reason: StopReason
    # Why there is no real report (its hypotheses are then empty); None when there is one.
    error: str | None
    tool_calls: int
    input_tokens: int
    output_tokens: int
    # None when the model has no known price.
    cost_usd: float | None
    duration_s: float

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class Investigation:
    """One run of the loop. Create a new object for every incident."""

    def __init__(
        self,
        llm: LLMClient,
        runner: ToolRunner,
        catalog: Catalog,
        model: str,
        limits: Limits | None = None,
        thinking_level: ThinkingLevel | None = None,
        toolset: Toolset = PARAMETERISED,
        timer: Callable[[], float] = time.monotonic,
    ) -> None:
        self._llm = llm
        self._runner = runner
        self._catalog = catalog
        self._model = model
        self._limits = limits or Limits()
        self._thinking_level = thinking_level
        self._tools = tuple(ToolSpec(**t.declaration()) for t in toolset.tools)
        self._system = system_prompt(catalog, self._limits.max_tool_calls, toolset)
        self._schema = _report_schema()
        self._timer = timer
        self._began = timer()

        self._messages: list[Message] = []
        self._ids: dict[str, str] = {}  # T1 -> tool_calls.id
        self._citable: list[str] = []  # aliases of calls that returned data
        self._runbooks: set[str] = set()
        self._tool_calls = 0
        self._input_tokens = 0
        self._output_tokens = 0
        self._cost: float | None = 0.0
        # Expected input size of the next model call.
        self._next_input = 0

    # --- limits -------------------------------------------------------------------------

    def _seconds_left(self) -> float:
        return self._limits.max_seconds - (self._timer() - self._began)

    def _tokens_left(self) -> int:
        return self._limits.max_tokens - self._input_tokens - self._output_tokens

    def _limit_reached(self) -> StopReason | None:
        """The limit that rules out another turn with tools followed by a final answer."""
        if self._tool_calls >= self._limits.max_tool_calls:
            return "tool_limit"
        if self._seconds_left() < FINAL_SECONDS + MIN_CALL_SECONDS:
            return "time_limit"
        turn = self._next_input + TURN_OUTPUT_TOKENS
        final = turn + TURN_RESULT_TOKENS + FINAL_OUTPUT_TOKENS
        if turn + final > self._tokens_left():
            return "token_limit"
        return None

    def _can_answer(self) -> StopReason | None:
        """The limit that rules out even a final answer."""
        if self._seconds_left() < MIN_CALL_SECONDS:
            return "time_limit"
        if self._next_input + FINAL_OUTPUT_TOKENS > self._tokens_left():
            return "token_limit"
        return None

    # --- steps --------------------------------------------------------------------------

    def _say(self, message: Message) -> None:
        self._messages.append(message)
        size = len(message.text) + sum(len(json.dumps(r.payload)) for r in message.results)
        self._next_input += size // CHARS_PER_TOKEN

    def _ask(self, *, final: bool) -> LLMResponse:
        seconds = self._seconds_left()
        response = self._llm.generate(
            LLMRequest(
                model=self._model,
                system=self._system,
                messages=tuple(self._messages),
                tools=self._tools,
                tool_mode="none" if final else "auto",
                response_schema=self._schema,
                thinking_level=self._thinking_level,
            ),
            timeout_s=seconds if final else seconds - FINAL_SECONDS,
        )
        self._input_tokens += response.usage.input_tokens
        self._output_tokens += response.usage.billable_output_tokens
        if self._cost is not None:
            self._cost = None if response.cost_usd is None else self._cost + response.cost_usd
        self._next_input = response.usage.total
        self._messages.append(Message(role="model", text=response.text, calls=response.calls))
        return response

    def _run_tools(self, response: LLMResponse, *, refuse: bool) -> None:
        results = []
        for call in response.calls:
            payload: JsonObject
            if (
                refuse
                or self._tool_calls >= self._limits.max_tool_calls
                or self._seconds_left() < MIN_CALL_SECONDS
            ):
                payload = {"error": "not run: the budget of this investigation is used up"}
            else:
                self._tool_calls += 1
                alias = f"T{self._tool_calls}"
                # Leave the time a final answer needs, but let a call run a second at least.
                seconds = max(self._seconds_left() - FINAL_SECONDS, 1.0)
                result = self._runner.call(call.name, call.arguments, timeout_s=seconds)
                self._ids[alias] = result.tool_call_id
                if result.status == "ok":
                    self._citable.append(alias)
                    for hit in result.payload.get("results", []):
                        self._runbooks.add(str(hit.get("doc_title")))
                payload = {"tool_call_id": alias, "result": result.payload}
            results.append(FunctionResult(id=call.id, name=call.name, payload=payload))
        self._say(Message(role="user", results=tuple(results)))

    def run(self, incident_id: str, brief: AlertBrief) -> LoopResult:
        self._began = self._timer()
        overhead = len(self._system) + len(json.dumps([t.model_dump() for t in self._tools]))
        self._next_input = overhead // CHARS_PER_TOKEN
        self._say(Message(role="user", text=alert_message(brief)))

        stop: StopReason | None = None  # set once: from then on only answers are accepted
        repairs = 0
        error = ""
        usable: ReportDraft | None = None  # the latest answer that is good enough
        while True:
            if stop is None:
                stop = self._limit_reached()
                if stop is not None and self._tool_calls > 0:
                    text = STOP_NOTICE.format(reason=stop.replace("_", " "))
                    self._say(Message(role="user", text=text))
            blocked = self._can_answer() if stop is not None else None
            if blocked is not None and usable is not None:
                report = self._to_report(incident_id, usable)
                return self._result(report, stop or blocked, None)
            if blocked is not None:
                error = error or f"no room left for an answer ({blocked})"
                return self._failed(incident_id, stop or blocked, error)

            final = stop is not None
            try:
                response = self._ask(final=final)
            except LLMError as exc:
                error = str(exc)
                if final or not self._citable:
                    return self._failed(incident_id, stop or "llm_error", error)
                stop = "llm_error"
                self._say(
                    Message(role="user", text=STOP_NOTICE.format(reason="the model is overloaded"))
                )
                continue

            if response.calls:
                self._run_tools(response, refuse=final)
                if not final:
                    continue
                problems = ["no more tools can be called"]
            else:
                try:
                    draft = parse_draft(response.text, self._citable, self._catalog)
                    return self._result(
                        self._to_report(incident_id, draft), stop or "completed", None
                    )
                except ReportError as exc:
                    problems, usable = exc.problems, exc.usable or usable
            error = "invalid report: " + "; ".join(problems)
            log.info("%s: attempt %d rejected: %s", incident_id, repairs + 1, error)
            if repairs == MAX_REPAIRS and usable is not None:
                report = self._to_report(incident_id, usable)
                return self._result(report, stop or "completed", None)
            if repairs == MAX_REPAIRS:
                return self._failed(incident_id, stop or "completed", error)
            repairs += 1
            self._say(Message(role="user", text=repair_message(problems)))

    # --- results ------------------------------------------------------------------------

    def _to_report(self, incident_id: str, draft: ReportDraft) -> IncidentReport:
        hypotheses = [
            h.model_copy(
                update={
                    "evidence": [
                        e.model_copy(update={"tool_call_id": self._ids[e.tool_call_id]})
                        for e in h.evidence
                    ]
                }
            )
            for h in draft.hypotheses
        ]
        return IncidentReport(
            incident_id=incident_id,
            is_false_alarm=draft.is_false_alarm,
            hypotheses=hypotheses,
            recommended_action=draft.recommended_action,
            target_deployment=draft.target_deployment,
            action_params=draft.action_params,
            # Only runbooks the agent was really shown.
            runbook_refs=[r for r in draft.runbook_refs if r in self._runbooks],
        )

    def _failed(self, incident_id: str, stop: StopReason, error: str) -> LoopResult:
        """No usable answer: an empty report that asks for nothing."""
        report = IncidentReport(
            incident_id=incident_id,
            is_false_alarm=False,
            hypotheses=[],
            recommended_action="no_action_monitor",
        )
        return self._result(report, stop, error)

    def _result(self, report: IncidentReport, stop: StopReason, error: str | None) -> LoopResult:
        return LoopResult(
            report=report,
            stop_reason=stop,
            error=error,
            tool_calls=self._tool_calls,
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            cost_usd=self._cost,
            duration_s=self._timer() - self._began,
        )
