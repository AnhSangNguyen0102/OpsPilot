"""The catalog of valid services, dependencies and namespaces (tools/catalog.yaml)."""

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel

CATALOG_PATH = Path(__file__).with_name("catalog.yaml")


class ServiceInfo(BaseModel):
    description: str
    dependencies: list[str]


class Catalog(BaseModel):
    namespaces: list[str]
    services: dict[str, ServiceInfo]
    dependencies: dict[str, str]
    metrics: dict[str, str]
    alerts: dict[str, str]

    def render(self) -> str:
        """Markdown section for the agent's system prompt."""
        lines = [f"Namespace: {', '.join(self.namespaces)}", "", "Services:"]
        for name, info in self.services.items():
            deps = ", ".join(info.dependencies) or "none"
            lines.append(f"- {name}: {info.description} Dependencies: {deps}.")
        lines += ["", "Dependency targets:"]
        lines += [f"- {name}: {text}" for name, text in self.dependencies.items()]
        lines += ["", "Metrics behind the tools:"]
        lines += [f"- {name}: {text}" for name, text in self.metrics.items()]
        lines += ["", "Alerts:"]
        lines += [f"- {name}: {text}" for name, text in self.alerts.items()]
        return "\n".join(lines)


@lru_cache(maxsize=1)
def load_catalog(path: Path = CATALOG_PATH) -> Catalog:
    return Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def render_catalog() -> str:
    return load_catalog().render()
