"""Investigate one stored incident: agent loop, verifier, result in the database.

The worker calls this for queued incidents. By hand, without Redis:
`uv run investigate <incident_id>` prints the report.
"""

import argparse
import logging
import sys
from datetime import UTC, datetime
from io import TextIOWrapper

from sqlalchemy import select
from sqlalchemy.orm import Session

from opspilot.agent.loop import Investigation as AgentRun
from opspilot.agent.loop import Limits
from opspilot.agent.prompts import PROMPT_VERSION, AlertBrief
from opspilot.agent.render import render_markdown
from opspilot.agent.toolsets import PARAMETERISED, Toolset
from opspilot.agent.verifier import RecordedCall, verify_report
from opspilot.backends.live import LiveBackend
from opspilot.config import Settings, get_settings
from opspilot.db.models import Incident, Investigation, ToolCall, new_id
from opspilot.db.session import session_factory
from opspilot.llm.client import LLMClient, build_llm_client
from opspilot.tools.base import ToolContext
from opspilot.tools.runbook_store import build_runbook_search
from opspilot.tools.runner import ToolRunner

log = logging.getLogger(__name__)


class IncidentNotFound(LookupError):
    pass


def investigate(
    session: Session,
    llm: LLMClient,
    ctx: ToolContext,
    settings: Settings,
    incident_id: str,
    toolset: Toolset = PARAMETERISED,
) -> Investigation:
    """Run the agent and store the verified report. An unusable answer is stored too."""
    incident = session.get(Incident, incident_id)
    if incident is None:
        raise IncidentNotFound(incident_id)
    incident.status = "investigating"
    session.commit()

    # Wall-clock time for the record; the agent itself reads the backend's clock.
    started_at = datetime.now(UTC)
    try:
        registry = {tool.name: tool for tool in toolset.tools}
        with ToolRunner(ctx, session, incident_id, registry=registry) as runner:
            outcome = AgentRun(
                llm,
                runner,
                ctx.catalog,
                model=settings.LLM_MODEL,
                limits=Limits(
                    settings.AGENT_MAX_TOOL_CALLS,
                    settings.AGENT_MAX_SECONDS,
                    settings.AGENT_MAX_TOKENS,
                ),
                thinking_level=settings.LLM_THINKING_LEVEL,
                toolset=toolset,
            ).run(
                incident_id,
                AlertBrief(
                    alertname=incident.alertname,
                    service=incident.service,
                    severity=incident.severity,
                    annotations=incident.annotations,
                    started_at=incident.started_at,
                    now=ctx.now(),
                ),
            )

        rows = session.scalars(select(ToolCall).where(ToolCall.incident_id == incident_id))
        calls = {row.id: RecordedCall(row.status, row.result) for row in rows}
        report, verification = verify_report(outcome.report, calls)
        record = Investigation(
            id=new_id("inv"),
            incident_id=incident_id,
            stop_reason=outcome.stop_reason,
            error=outcome.error,
            report=report.model_dump(mode="json"),
            verification=verification.model_dump(mode="json"),
            model=settings.LLM_MODEL,
            prompt_version=PROMPT_VERSION,
            tool_call_count=outcome.tool_calls,
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
            cost_usd=outcome.cost_usd,
            started_at=started_at,
            duration_s=round(outcome.duration_s, 2),
        )
        session.add(record)
        incident.status = "failed" if outcome.error else "reported"
        session.commit()
    except Exception:
        session.rollback()
        incident.status = "failed"
        session.commit()
        raise
    log.info(
        "%s: %s after %.1f s, %d tool calls, %d tokens, evidence %d/%d verified",
        incident_id,
        outcome.error or outcome.stop_reason,
        outcome.duration_s,
        outcome.tool_calls,
        outcome.total_tokens,
        verification.verified_count,
        len(verification.checks),
    )
    return record


def investigate_live(settings: Settings, incident_id: str) -> tuple[Incident, Investigation]:
    """Against the running cluster and the real model."""
    ctx = ToolContext(LiveBackend.from_settings(settings), runbooks=build_runbook_search(settings))
    with session_factory(settings.DATABASE_URL)() as session:
        record = investigate(session, build_llm_client(settings), ctx, settings, incident_id)
        incident = session.get(Incident, incident_id)
        assert incident is not None
        return incident, record


def main() -> None:
    parser = argparse.ArgumentParser(description="Investigate one incident and print the report.")
    parser.add_argument("incident_id")
    args = parser.parse_args()
    settings = get_settings()
    logging.basicConfig(level=settings.LOG_LEVEL)
    if isinstance(sys.stdout, TextIOWrapper):  # Windows consoles default to a legacy code page
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        incident, record = investigate_live(settings, args.incident_id)
    except IncidentNotFound:
        sys.exit(f"no incident {args.incident_id!r} in {settings.DATABASE_URL.split('@')[-1]}")
    print(render_markdown(incident, record))
