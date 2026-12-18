from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from faults.catalog import Catalog, Scenario, load_catalog
from faults.cli import SHOPLITE_SERVICES, Injector, cli


def test_shipped_catalog_is_valid_and_covers_every_category() -> None:
    catalog = load_catalog()

    assert {s.category for s in catalog.scenarios} >= {
        "app_bug",
        "dependency_latency",
        "resource_oom",
        "k8s_config",
        "db_pool",
    }
    assert catalog.get("redis_latency") is not None


def _scenario(**overrides: Any) -> dict[str, Any]:
    return {
        "name": "x",
        "category": "app_bug",
        "description": "d",
        "expected_action": "rollback_deploy",
        **overrides,
    }


@pytest.mark.parametrize(
    "scenario",
    [
        _scenario(),  # no mechanism
        _scenario(
            app={"service": "orders", "config": {"error_rate": 1}},
            toxic={"proxy": "redis", "type": "latency", "attributes": {"latency": 1}},
        ),
        _scenario(k8s={"deployment": "orders", "action": "scale"}),  # replicas missing
        _scenario(category="network", app={"service": "orders", "config": {}}),
    ],
)
def test_invalid_scenarios_are_rejected(scenario: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Scenario.model_validate(scenario)


def test_duplicate_names_are_rejected() -> None:
    entry = _scenario(app={"service": "orders", "config": {"error_rate": 1}})

    with pytest.raises(ValidationError, match="duplicate"):
        Catalog.model_validate({"scenarios": [entry, entry]})


def test_catalog_file_must_exist(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_catalog(tmp_path / "missing.yaml")


class Recorder:
    """Fakes for the three backends; records every call in order."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.changed: list[str] = []

    def service(self, name: str) -> httpx.Client:
        def handle(request: httpx.Request) -> httpx.Response:
            self.calls.append(("http", name, request.method, request.url.path, request.content))
            if request.method == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json={"error_rate": 0.0, "latency_ms": 0})

        return httpx.Client(base_url=f"http://{name}", transport=httpx.MockTransport(handle))

    # Toxiproxy
    def add_toxic(self, *args: Any) -> None:
        self.calls.append(("toxic", *args))

    def proxies(self) -> dict[str, Any]:
        return {"redis": {"toxics": []}}

    # K8sFaults
    def set_image(self, *args: Any) -> None:
        self.calls.append(("image", *args))

    def scale(self, *args: Any) -> None:
        self.calls.append(("scale", *args))

    def wait_ready(self, names: list[str]) -> None:
        self.calls.append(("wait", names))

    def __getattr__(self, name: str) -> Any:
        def record(*args: Any) -> list[str]:
            self.calls.append((name, *args))
            return self.changed if name == "reset" else []

        return record


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def injector(recorder: Recorder) -> Injector:
    return Injector(recorder.service, recorder, recorder)  # type: ignore[arg-type]


def test_inject_app_fault_puts_the_config(injector: Injector, recorder: Recorder) -> None:
    scenario = load_catalog().get("orders_errors_15")
    assert scenario is not None

    injector.inject(scenario)

    assert recorder.calls == [
        ("http", "orders", "PUT", "/admin/faults", b'{"error_rate":0.15}'),
    ]


def test_inject_toxic_names_it_after_proxy_and_type(injector: Injector, recorder: Recorder) -> None:
    scenario = load_catalog().get("redis_latency")
    assert scenario is not None

    injector.inject(scenario)

    assert recorder.calls == [("toxic", "redis", "redis_latency", "latency", {"latency": 1000})]


def test_inject_k8s_fault_calls_the_matching_action(injector: Injector, recorder: Recorder) -> None:
    for name in ("orders_bad_image_tag", "payments_scaled_to_zero"):
        scenario = load_catalog().get(name)
        assert scenario is not None
        injector.inject(scenario)

    assert recorder.calls == [
        ("image", "orders", "shoplite:does-not-exist"),
        ("scale", "payments", 0),
    ]


def test_inject_load_spike_starts_a_job(injector: Injector, recorder: Recorder) -> None:
    scenario = load_catalog().get("load_spike")
    assert scenario is not None and scenario.category == "false_alarm"

    injector.inject(scenario)

    assert recorder.calls == [("start_load", 24, 120)]


def test_reset_restores_deployments_first_then_waits(
    injector: Injector, recorder: Recorder
) -> None:
    recorder.changed = ["payments"]

    injector.reset(wait=True)

    kinds = [call[0] for call in recorder.calls]
    # spike Jobs, Deployments, wait for them, then Toxiproxy
    assert kinds[:4] == ["stop_load", "reset", "wait", "reset"]
    cleared = [call[1] for call in recorder.calls if call[0] == "http"]
    assert cleared == list(SHOPLITE_SERVICES)


def test_reset_skips_waiting_when_nothing_changed(injector: Injector, recorder: Recorder) -> None:
    injector.reset(wait=True)

    assert "wait" not in [call[0] for call in recorder.calls]


def test_list_command_prints_every_scenario() -> None:
    result = CliRunner().invoke(cli, ["list"])

    assert result.exit_code == 0
    assert len(result.output.splitlines()) == len(load_catalog().scenarios)


def test_inject_unknown_scenario_exits_1() -> None:
    result = CliRunner().invoke(cli, ["inject", "no_such_fault"])

    assert result.exit_code == 1
    assert "unknown scenario" in result.output
