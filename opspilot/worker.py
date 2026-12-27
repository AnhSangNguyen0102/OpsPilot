"""arq worker that investigates incidents. Run: `uv run arq opspilot.worker.WorkerSettings`."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from arq import cron
from arq.connections import ArqRedis, RedisSettings
from sqlalchemy import select

from opspilot.agent.investigate import investigate_live
from opspilot.config import Settings, get_settings
from opspilot.db.models import Incident
from opspilot.db.session import session_factory
from opspilot.queue import JOB_NAME

log = logging.getLogger(__name__)

# Older open incidents are history (stored while no worker existed), not work.
SWEEP_WINDOW = timedelta(hours=1)


async def investigate_incident(ctx: dict[str, Any], incident_id: str) -> str:
    settings: Settings = ctx["settings"]
    # The loop is synchronous code; a thread keeps the worker's health checks running.
    _, record = await asyncio.to_thread(investigate_live, settings, incident_id)
    return record.id


def open_incidents(settings: Settings, now: datetime) -> list[str]:
    with session_factory(settings.DATABASE_URL)() as session:
        return list(
            session.scalars(
                select(Incident.id)
                .where(Incident.status == "open", Incident.first_seen_at >= now - SWEEP_WINDOW)
                .order_by(Incident.first_seen_at)
            )
        )


async def sweep_open_incidents(ctx: dict[str, Any]) -> None:
    """Queue recent incidents nobody works on: Redis was down when their alert arrived."""
    redis: ArqRedis = ctx["redis"]
    for incident_id in await asyncio.to_thread(open_incidents, ctx["settings"], datetime.now(UTC)):
        # A job that is queued or running already keeps its id, so this adds nothing twice.
        if await redis.enqueue_job(JOB_NAME, incident_id, _job_id=incident_id):
            log.info("queued %s from the sweep", incident_id)


async def startup(ctx: dict[str, Any]) -> None:
    ctx["settings"] = get_settings()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [investigate_incident]
    cron_jobs: ClassVar[list[Any]] = [cron(sweep_open_incidents, second=0, run_at_startup=True)]
    on_startup = startup
    redis_settings = RedisSettings.from_dsn(get_settings().REDIS_URL or "redis://127.0.0.1:6380/0")
    # Two at a time: each one keeps Prometheus, Loki and the model busy.
    max_jobs = 2
    # The loop stops itself at AGENT_MAX_SECONDS; this only catches a hung one.
    job_timeout = 180
    # A second try covers a worker restart in the middle of an investigation.
    max_tries = 2
