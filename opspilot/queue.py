"""Hand-off from the webhook to the investigation worker.

The webhook answers 202 at once and leaves the investigation to a worker. Task 4.1 adds
the arq (Redis) queue and the worker; until then new incidents are only logged.
"""

import logging
from typing import Protocol

log = logging.getLogger(__name__)


class InvestigationQueue(Protocol):
    def enqueue(self, incident_id: str) -> None:
        """Schedule `investigate_incident(incident_id)`."""
        ...


class LoggingQueue:
    """Placeholder queue: records the request, starts nothing."""

    def enqueue(self, incident_id: str) -> None:
        log.info("investigation requested for %s (no worker before task 4.1)", incident_id)


def get_queue() -> InvestigationQueue:
    """FastAPI dependency."""
    return LoggingQueue()
