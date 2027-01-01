"""The incident report (plan section 3.6, docs/templates/incident-report.md).

The model fills in a `ReportDraft`; `IncidentReport` adds the incident id, which the model
has no reason to know. Rules Pydantic can express live on the models. Rules that depend on
the investigation (does T3 exist? is "checkout" a service?) are in `draft_problems`.
"""

from collections.abc import Collection
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from opspilot.tools.catalog import Catalog

Category = Literal[
    "app_bug", "dependency_latency", "resource_oom", "k8s_config", "db_pool", "false_alarm"
]
Action = Literal["rollback_deploy", "scale_replicas", "restart_pods", "no_action_monitor"]


class ReportError(ValueError):
    """A model answer that is not a valid report. `problems` is shown to the model.

    `usable` is the report when its only fault is a category that does not fit the component:
    worth a correction, but better than no report when there is no room left for one.
    """

    def __init__(self, problems: list[str], usable: "ReportDraft | None" = None) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems
        self.usable = usable


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EvidenceItem(_Strict):
    tool_call_id: str = Field(
        min_length=1, description="Id of the tool call that returned the value, e.g. T2."
    )
    metric_or_field: str = Field(
        min_length=1,
        description="Field of that result, e.g. error_rate_pct or events[0].reason.",
    )
    claimed_value: float | str = Field(description="The value, copied from the result.")
    unit: str = Field(description="%, ms, s, MiB, count... Empty for text.")
    summary: str = Field(description="What the value shows, in one short sentence.")


class Hypothesis(_Strict):
    rank: int = Field(ge=1, le=3)
    category: Category
    component: str = Field(description="Service or dependency at fault, from the catalog.")
    root_cause: str = Field(min_length=1, description="The specific cause, one or two sentences.")
    confidence: float = Field(ge=0, le=1)
    evidence: list[EvidenceItem] = Field(min_length=1, max_length=5)


class ActionParams(_Strict):
    replicas: int | None = Field(default=None, ge=1, le=5, description="For scale_replicas.")
    revision: int | None = Field(
        default=None, ge=1, description="For rollback_deploy: the revision to return to."
    )


class ReportDraft(_Strict):
    # First on purpose: a model without room to think commits to whatever field comes first.
    analysis: str = Field(
        description="Before you decide: what is abnormal now, what is normal, and which "
        "component explains both. Two to four short sentences."
    )
    is_false_alarm: bool
    hypotheses: list[Hypothesis] = Field(
        min_length=1, max_length=3, description="Most likely first."
    )
    recommended_action: Action
    target_deployment: str | None = Field(
        default=None, description="Deployment the action applies to; null for no_action_monitor."
    )
    action_params: ActionParams = Field(default_factory=ActionParams)
    runbook_refs: list[str] = Field(
        default_factory=list, description="doc_title of the runbooks used."
    )

    @model_validator(mode="after")
    def _consistent(self) -> "ReportDraft":
        ranks = [h.rank for h in self.hypotheses]
        if ranks != list(range(1, len(ranks) + 1)):
            raise ValueError(f"hypotheses must be ordered with ranks 1, 2, 3; got {ranks}")
        if self.is_false_alarm != (self.hypotheses[0].category == "false_alarm"):
            raise ValueError(
                "is_false_alarm must be true exactly when hypothesis 1 has category false_alarm"
            )
        if self.recommended_action == "no_action_monitor":
            return self
        if self.is_false_alarm:
            raise ValueError("a false alarm needs recommended_action no_action_monitor")
        if self.target_deployment is None:
            raise ValueError(f"{self.recommended_action} needs target_deployment")
        if self.recommended_action == "scale_replicas" and self.action_params.replicas is None:
            raise ValueError("scale_replicas needs action_params.replicas")
        return self


class IncidentReport(BaseModel):
    """What a person reads. `hypotheses` is empty only when the investigation failed."""

    incident_id: str
    is_false_alarm: bool
    hypotheses: list[Hypothesis] = Field(max_length=3)
    recommended_action: Action
    target_deployment: str | None = None
    action_params: ActionParams = Field(default_factory=ActionParams)
    runbook_refs: list[str] = Field(default_factory=list)


def report_schema() -> dict[str, Any]:
    """JSON schema of the answer, for structured output."""
    return ReportDraft.model_json_schema()


def draft_problems(draft: ReportDraft, citable_ids: Collection[str], catalog: Catalog) -> list[str]:
    problems = []
    components = {*catalog.services, *catalog.dependencies}
    for hypothesis in draft.hypotheses:
        where = f"hypothesis {hypothesis.rank}"
        if hypothesis.component not in components:
            problems.append(
                f"{where}: unknown component {hypothesis.component!r}; "
                f"valid: {', '.join(sorted(components))}"
            )
        for item in hypothesis.evidence:
            if item.tool_call_id not in citable_ids:
                valid = ", ".join(citable_ids) or "none yet, call a tool first"
                problems.append(
                    f"{where}: tool_call_id {item.tool_call_id!r} is not a successful call of "
                    f"this investigation; valid: {valid}"
                )
    target = draft.target_deployment
    if target is not None and target not in catalog.services:
        valid = ", ".join(catalog.services)
        problems.append(f"unknown target_deployment {target!r}; valid: {valid}")
    return problems


def misfits(draft: ReportDraft, catalog: Catalog) -> list[str]:
    """Hypotheses whose category cannot belong to their component."""
    external = catalog.dependencies.keys() - catalog.services.keys()
    problems = []
    for hypothesis in draft.hypotheses:
        where, component = f"hypothesis {hypothesis.rank}", hypothesis.component
        if hypothesis.category == "dependency_latency" and component not in external:
            problems.append(
                f"{where}: dependency_latency is for {', '.join(sorted(external))}; when a "
                "service is slow while its own dependencies are fast, the category is app_bug"
            )
        elif component in external and hypothesis.category not in {
            "dependency_latency",
            "false_alarm",
        }:
            problems.append(
                f"{where}: {hypothesis.category} needs a service as component, not {component!r}"
            )
    return problems


def parse_draft(text: str, citable_ids: Collection[str], catalog: Catalog) -> ReportDraft:
    """The report in a model answer. Raises ReportError listing everything wrong with it."""
    try:
        draft = ReportDraft.model_validate_json(text)
    except ValidationError as exc:
        raise ReportError(
            [
                f"{'.'.join(str(p) for p in e['loc']) or 'report'}: {e['msg']}"
                for e in exc.errors(include_url=False, include_input=False)
            ]
        ) from exc
    problems = draft_problems(draft, citable_ids, catalog)
    if problems:
        raise ReportError(problems + misfits(draft, catalog))
    if problems := misfits(draft, catalog):
        raise ReportError(problems, usable=draft)
    return draft
