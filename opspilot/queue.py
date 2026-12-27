"""Hand-off from the webhook to the investigation worker (opspilot/worker.py).

The webhook answers 202 at once; the investigation runs in an arq worker. Without
REDIS_URL new incidents are only stored and logged.
"""

import asyncio
import logging
from typing import Annotated, Protocol

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import Depends
from redis.exceptions import RedisError

from opspilot.config import Settings, get_settings

log = logging.getLogger(__name__)

JOB_NAME = "investigate_incident"


class InvestigationQueue(Protocol):
    def enqueue(self, incident_id: str) -> None:
        """Schedule `investigate_incident(incident_id)`."""
        ...


class LoggingQueue:
    """Used without Redis: records the request, starts nothing."""

    def enqueue(self, incident_id: str) -> None:
        log.info(
            "REDIS_URL is not set, nothing investigates %s; run: uv run investigate %s",
            incident_id,
            incident_id,
        )


class ArqQueue:
    def __init__(self, redis_url: str) -> None:
        # The webhook must answer quickly: one short attempt, the worker's sweep does the rest.
        self._settings = RedisSettings.from_dsn(redis_url)
        self._settings.conn_timeout = 2
        self._settings.conn_retries = 0

    async def _enqueue(self, incident_id: str) -> None:
        pool = await create_pool(self._settings)
        try:
            # The job id makes a second request for the same incident a no-op.
            await pool.enqueue_job(JOB_NAME, incident_id, _job_id=incident_id)
        finally:
            await pool.aclose()

    def enqueue(self, incident_id: str) -> None:
        """Never raises for a Redis failure: the incident is already stored, and failing the
        webhook would not help, since Alertmanager's retry is deduplicated. The worker picks
        up open incidents it was not told about (worker.sweep_open_incidents)."""
        try:
            asyncio.run(self._enqueue(incident_id))
        except (RedisError, OSError, TimeoutError):
            log.exception("could not queue %s; the worker's sweep will pick it up", incident_id)


def get_queue(settings: Annotated[Settings, Depends(get_settings)]) -> InvestigationQueue:
    """FastAPI dependency."""
    return ArqQueue(settings.REDIS_URL) if settings.REDIS_URL else LoggingQueue()
