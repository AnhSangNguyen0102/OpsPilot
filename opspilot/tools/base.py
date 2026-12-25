"""What a tool is, and the context every tool runs in (task 3.3).

A tool is a typed function: a Pydantic model for its arguments (its JSON schema is what the
model sees for function calling), and a JSON object as result. Tools only read: they get a
TelemetryBackend, never a Kubernetes client that can write (plan section 3.5).
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from opspilot.backends.base import TelemetryBackend
from opspilot.tools.catalog import Catalog, load_catalog
from opspilot.tools.runbook_index import RunbookSearch, default_index

JsonObject = dict[str, Any]


class ToolInputError(ValueError):
    """Arguments that are well-typed but name something that does not exist.

    The message is shown to the model, so it lists the valid values.
    """


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class ToolContext:
    backend: TelemetryBackend
    catalog: Catalog = field(default_factory=load_catalog)
    runbooks: RunbookSearch = field(default_factory=default_index)

    def now(self) -> datetime:
        return self.backend.now()

    def check_service(self, service: str) -> None:
        if service not in self.catalog.services:
            valid = ", ".join(self.catalog.services)
            raise ToolInputError(f"unknown service {service!r}; valid services: {valid}")

    def check_namespace(self, namespace: str) -> None:
        if namespace not in self.catalog.namespaces:
            valid = ", ".join(self.catalog.namespaces)
            raise ToolInputError(f"namespace {namespace!r} is not covered; valid: {valid}")

    def check_dependency(self, service: str, target: str) -> None:
        self.check_service(service)
        targets = self.catalog.services[service].dependencies
        if target not in targets:
            valid = ", ".join(targets) or "none"
            raise ToolInputError(
                f"{service} has no dependency {target!r}; its dependencies: {valid}"
            )


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[ToolArgs]
    run: Callable[[ToolContext, Any], JsonObject]
    # Every tool the agent can call must be read-only; tests/unit/tools checks it.
    read_only: bool = True

    def declaration(self) -> JsonObject:
        """Name, description and JSON schema of the arguments, for function calling."""
        schema = self.args.model_json_schema()
        schema.pop("title", None)
        return {"name": self.name, "description": self.description, "parameters": schema}


def round2(value: float | None) -> float | None:
    """Two decimals: enough for the model, and what the verifier compares against."""
    return None if value is None else round(value, 2)
