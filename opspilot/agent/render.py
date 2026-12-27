"""An investigation as Markdown, after docs/templates/incident-report.md."""

from opspilot.agent.schema import IncidentReport
from opspilot.agent.verifier import Verification
from opspilot.db.models import Incident, Investigation


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(incident: Incident, record: Investigation) -> str:
    report = IncidentReport.model_validate(record.report)
    verification = Verification.model_validate(record.verification)
    lines = [
        f"## Incident {incident.id}: {incident.alertname} on {incident.service or 'unknown'}",
        "",
        f"Alert fired {incident.started_at:%Y-%m-%d %H:%M:%S} UTC. "
        f"Investigated by {record.model}, prompt {record.prompt_version}.",
        "",
    ]
    if record.error:
        lines += [f"**No usable report** ({record.stop_reason}): {record.error}", ""]
    elif record.stop_reason != "completed":
        lines += [f"**Incomplete:** stopped early ({record.stop_reason}).", ""]
    if report.is_false_alarm:
        lines += ["**Assessed as a false alarm.**", ""]

    checks = iter(verification.checks)
    for h in report.hypotheses:
        lines += [
            f"### H{h.rank}. {h.component}: {h.category} (confidence {h.confidence:.2f})",
            "",
            h.root_cause,
            "",
            "| Evidence | Claimed | Recorded | Verdict | Source |",
            "|---|---|---|---|---|",
        ]
        for item, check in zip(h.evidence, checks, strict=False):
            recorded = "-" if check.actual is None else check.actual
            lines.append(
                f"| {_cell(item.summary)} (`{item.metric_or_field}`) | {_cell(check.claimed)} "
                f"| {_cell(recorded)} | {check.verdict} | `{item.tool_call_id}` |"
            )
        lines.append("")

    params = report.action_params.model_dump(exclude_none=True)
    action: str = report.recommended_action
    if report.target_deployment:
        action += f" on `{report.target_deployment}`"
    if params:
        action += " with " + ", ".join(f"{k}={v}" for k, v in params.items())
    if report.recommended_action != "no_action_monitor":
        action += " (needs approval)"
    lines += [f"**Suggested action:** {action}", ""]
    if report.runbook_refs:
        lines += [f"**Runbooks:** {', '.join(report.runbook_refs)}", ""]
    if verification.warnings:
        lines += ["**Evidence warnings:**", *(f"- {w}" for w in verification.warnings), ""]
    cost = "unknown" if record.cost_usd is None else f"${record.cost_usd:.4f}"
    lines.append(
        f"Tool calls: {record.tool_call_count} · tokens in/out: {record.input_tokens}/"
        f"{record.output_tokens} · cost: {cost} · duration: {record.duration_s:.1f} s"
    )
    return "\n".join(lines)
