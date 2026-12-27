"""Load and validate faults/catalog.yaml."""

from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

CATALOG_PATH = Path(__file__).with_name("catalog.yaml")

Category = Literal[
    "app_bug", "dependency_latency", "resource_oom", "k8s_config", "db_pool", "false_alarm"
]
Action = Literal["rollback_deploy", "scale_replicas", "restart_pods", "no_action_monitor"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AppFault(_Strict):
    """PUT /admin/faults on one service; the service validates `config`."""

    service: str
    config: dict[str, float | int]


class ToxicFault(_Strict):
    proxy: str
    type: Literal["latency", "timeout"]
    attributes: dict[str, int]


class K8sFault(_Strict):
    deployment: str
    action: Literal["image", "env", "memory_limit", "scale"]
    image: str | None = None
    env_name: str | None = None
    env_value: str | None = None
    memory_limit: str | None = None
    replicas: int | None = None

    @model_validator(mode="after")
    def _has_its_parameters(self) -> Self:
        needed = {
            "image": ("image",),
            "env": ("env_name", "env_value"),
            "memory_limit": ("memory_limit",),
            "scale": ("replicas",),
        }[self.action]
        missing = [field for field in needed if getattr(self, field) is None]
        if missing:
            raise ValueError(f"action {self.action} needs {', '.join(missing)}")
        return self


class LoadSpike(_Strict):
    """Extra Locust users for a while, on top of the background load (task 2.6)."""

    users: int
    duration_s: int


class Scenario(_Strict):
    name: str
    category: Category
    description: str
    expected_action: Action
    # The fault clears by itself after this long: a blip that is over when the alert fires.
    clear_after_s: int | None = None
    app: AppFault | None = None
    toxic: ToxicFault | None = None
    k8s: K8sFault | None = None
    load: LoadSpike | None = None

    @model_validator(mode="after")
    def _exactly_one_mechanism(self) -> Self:
        if sum(m is not None for m in (self.app, self.toxic, self.k8s, self.load)) != 1:
            raise ValueError(f"scenario {self.name} needs exactly one of app, toxic, k8s, load")
        return self


class Catalog(_Strict):
    scenarios: list[Scenario]

    @model_validator(mode="after")
    def _unique_names(self) -> Self:
        names = [s.name for s in self.scenarios]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise ValueError(f"duplicate scenario names: {', '.join(duplicates)}")
        return self

    def get(self, name: str) -> Scenario | None:
        return next((s for s in self.scenarios if s.name == name), None)


def load_catalog(path: Path = CATALOG_PATH) -> Catalog:
    return Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
