import base64
import copy
import gzip
import json
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from kubernetes import client as k8s

from faults.k8s import FaultError, K8sFaults, decode_helm_release


def _deployment(name: str, **container: Any) -> dict[str, Any]:
    spec = {"name": name, "image": "shoplite:dev", **container}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "generation": 1},
        "spec": {"replicas": 1, "template": {"spec": {"containers": [spec]}}},
    }


DECLARED = {
    "orders": _deployment(
        "orders",
        env=[
            {"name": "SHOPLITE_INVENTORY_URL", "value": "http://inventory:8000"},
            {"name": "SHOPLITE_DATABASE_URL", "valueFrom": {"secretKeyRef": {"name": "db"}}},
        ],
        resources={"limits": {"memory": "192Mi"}, "requests": {"memory": "96Mi"}},
    ),
    "payments": _deployment("payments", resources={"limits": {"memory": "160Mi"}}),
}


def _helm_secret(manifest: str) -> SimpleNamespace:
    """A Helm 3 release Secret as the API returns it: data values are base64 strings."""
    release = base64.b64encode(gzip.compress(json.dumps({"manifest": manifest}).encode()))
    return SimpleNamespace(data={"release": base64.b64encode(release).decode()})


class FakeApps:
    def __init__(self, deployments: dict[str, dict[str, Any]]) -> None:
        self.deployments = copy.deepcopy(deployments)
        self.replaced: list[str] = []

    def read_namespaced_deployment(self, name: str, namespace: str) -> dict[str, Any]:
        if name not in self.deployments:
            raise k8s.ApiException(status=404, reason="Not Found")
        return copy.deepcopy(self.deployments[name])

    def replace_namespaced_deployment(
        self, name: str, namespace: str, body: dict[str, Any]
    ) -> None:
        self.deployments[name] = copy.deepcopy(body)
        self.replaced.append(name)

    def patch_namespaced_deployment_scale(
        self, name: str, namespace: str, body: dict[str, Any]
    ) -> None:
        self.deployments[name]["spec"]["replicas"] = body["spec"]["replicas"]


class FakeCore:
    def __init__(self, manifest: str | None) -> None:
        self.manifest = manifest
        self.selectors: list[str] = []

    def list_namespaced_secret(self, namespace: str, label_selector: str) -> SimpleNamespace:
        self.selectors.append(label_selector)
        items = [] if self.manifest is None else [_helm_secret(self.manifest)]
        return SimpleNamespace(items=items)


def _manifest() -> str:
    service = {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "orders"}}
    return yaml.safe_dump_all([service, *DECLARED.values()])


@pytest.fixture
def apps() -> FakeApps:
    return FakeApps(DECLARED)


@pytest.fixture
def faults(apps: FakeApps) -> K8sFaults:
    core = FakeCore(_manifest())
    return K8sFaults(k8s.ApiClient(), apps=apps, core=core)  # type: ignore[arg-type]


def _orders(apps: FakeApps) -> dict[str, Any]:
    container: dict[str, Any] = apps.deployments["orders"]["spec"]["template"]["spec"][
        "containers"
    ][0]
    return container


def test_decode_helm_release_reads_the_manifest() -> None:
    secret = _helm_secret("kind: Deployment")

    assert decode_helm_release(secret.data["release"]) == {"manifest": "kind: Deployment"}


def test_set_env_replaces_a_variable_that_came_from_a_secret(
    faults: K8sFaults, apps: FakeApps
) -> None:
    faults.set_env("orders", "SHOPLITE_DATABASE_URL", "postgresql://nowhere")

    env = {e["name"]: e for e in _orders(apps)["env"]}
    assert env["SHOPLITE_DATABASE_URL"] == {
        "name": "SHOPLITE_DATABASE_URL",
        "value": "postgresql://nowhere",
    }
    assert env["SHOPLITE_INVENTORY_URL"]["value"] == "http://inventory:8000"


def test_set_memory_limit_lowers_request_too(faults: K8sFaults, apps: FakeApps) -> None:
    faults.set_memory_limit("orders", "48Mi")

    assert _orders(apps)["resources"] == {
        "limits": {"memory": "48Mi"},
        "requests": {"memory": "48Mi"},
    }


def test_reset_undoes_every_kind_of_fault(faults: K8sFaults, apps: FakeApps) -> None:
    faults.set_image("orders", "shoplite:does-not-exist")
    faults.set_env("orders", "SHOPLITE_INVENTORY_URL", "http://inventory-v2:8000")
    faults.set_memory_limit("orders", "48Mi")
    faults.scale("payments", 0)
    apps.replaced.clear()

    changed = faults.reset()

    assert sorted(changed) == ["orders", "payments"]
    assert apps.deployments == DECLARED


def test_reset_leaves_clean_deployments_alone(faults: K8sFaults, apps: FakeApps) -> None:
    assert faults.reset() == []
    assert apps.replaced == []


def test_reset_removes_fields_the_chart_does_not_set(faults: K8sFaults, apps: FakeApps) -> None:
    faults.set_env("payments", "EXTRA", "1")

    faults.reset()

    assert "env" not in apps.deployments["payments"]["spec"]["template"]["spec"]["containers"][0]


def test_reset_reads_the_deployed_release_of_the_namespace(apps: FakeApps) -> None:
    core = FakeCore(_manifest())
    faults = K8sFaults(k8s.ApiClient(), "shop", "rel", apps=apps, core=core)  # type: ignore[arg-type]

    faults.reset()

    assert core.selectors == ["owner=helm,name=rel,status=deployed"]


def test_reset_without_a_release_fails_clearly(apps: FakeApps) -> None:
    faults = K8sFaults(k8s.ApiClient(), apps=apps, core=FakeCore(None))  # type: ignore[arg-type]

    with pytest.raises(FaultError, match="no deployed Helm release"):
        faults.reset()


def test_unknown_deployment_fails_clearly(faults: K8sFaults) -> None:
    with pytest.raises(FaultError, match="shoplite/nope"):
        faults.set_image("nope", "x")
