import pytest
from sqlalchemy.orm import Session

from opspilot.agent.investigate import IncidentNotFound, investigate
from opspilot.agent.render import render_markdown
from opspilot.config import Settings
from opspilot.db.models import Incident, Investigation
from opspilot.tools.base import ToolContext
from tests.unit.agent.fakes import ScriptedModel, answer, client, draft, tool_turn
from tests.unit.tools.fakes import FakeBackend, series

SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]


def _run(session: Session, incident_id: str, *turns: object) -> tuple[Incident, Investigation]:
    ctx = ToolContext(FakeBackend(metrics=[(('status=~"5.."',), series(13.0))]))
    llm = client(ScriptedModel(*turns))  # type: ignore[arg-type]
    record = investigate(session, llm, ctx, SETTINGS, incident_id)
    session.expire_all()
    incident = session.get(Incident, incident_id)
    assert incident is not None
    return incident, record


def test_a_verified_report_is_stored(session: Session, incident_id: str) -> None:
    incident, record = _run(session, incident_id, tool_turn(), answer(draft()))

    assert incident.status == "reported"
    assert (record.stop_reason, record.error, record.tool_call_count) == ("completed", None, 1)
    assert record.report["hypotheses"][0]["confidence"] == 0.8
    assert record.verification["checks"][0]["verdict"] == "VERIFIED"
    text = render_markdown(incident, record)
    assert "### H1. orders: app_bug (confidence 0.80)" in text
    assert "rollback_deploy on `orders` (needs approval)" in text


def test_a_made_up_number_is_flagged(session: Session, incident_id: str) -> None:
    incident, record = _run(session, incident_id, tool_turn(), answer(draft(value=55.0)))

    assert record.report["hypotheses"][0]["confidence"] == 0.0
    assert "H1 MISMATCH: error_rate_pct claimed 55.0 %" in render_markdown(incident, record)


def test_an_unusable_answer_marks_the_incident_failed(session: Session, incident_id: str) -> None:
    incident, record = _run(session, incident_id, RuntimeError("503"))

    assert incident.status == "failed"
    assert "503" in (record.error or "")
    assert "No usable report" in render_markdown(incident, record)


def test_unknown_incident(session: Session) -> None:
    with pytest.raises(IncidentNotFound):
        investigate(
            session,
            client(ScriptedModel(answer("x"))),
            ToolContext(FakeBackend()),
            SETTINGS,
            "nope",
        )
