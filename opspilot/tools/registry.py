"""The seven read-only tools the agent can call (plan section 3.5)."""

from opspilot.tools import k8s, logs, metrics, runbooks
from opspilot.tools.base import JsonObject, Tool

ALL_TOOLS: list[Tool] = [*metrics.TOOLS, *logs.TOOLS, *k8s.TOOLS, *runbooks.TOOLS]
REGISTRY: dict[str, Tool] = {tool.name: tool for tool in ALL_TOOLS}


def declarations() -> list[JsonObject]:
    """Function declarations for the LLM (name, description, JSON schema of arguments)."""
    return [tool.declaration() for tool in ALL_TOOLS]
