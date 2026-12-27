"""`faults` CLI (task 2.4): list, inject and reset the scenarios of faults/catalog.yaml.

Talks to the cluster of the current kubeconfig context. Service admin endpoints and the
Toxiproxy API are reached through the API server's service proxy, so no port-forward is
needed. Run with `uv run faults --help`.
"""

import time
from collections.abc import Callable
from typing import Annotated

import httpx
import typer

from faults.catalog import Scenario, load_catalog
from faults.k8s import (
    DEFAULT_NAMESPACE,
    DEFAULT_RELEASE,
    FaultError,
    K8sFaults,
    load_api_client,
    service_client,
)
from faults.toxiproxy import Toxiproxy, ToxiproxyError

# Services that serve /admin/faults. Their fault config lives in pod memory (and the pod's
# emptyDir); with more than one replica the service proxy reaches only one pod.
SHOPLITE_SERVICES = ("orders", "inventory", "payments", "payment-mock")
SERVICE_PORT = 8000
TOXIPROXY_PORT = 8474


class Injector:
    """Applies and undoes scenarios; the CLI commands are thin wrappers around it."""

    def __init__(
        self,
        service: Callable[[str], httpx.Client],
        toxiproxy: Toxiproxy,
        k8s: K8sFaults,
    ) -> None:
        self._service = service
        self._toxiproxy = toxiproxy
        self._k8s = k8s

    def inject(self, scenario: Scenario) -> str:
        if scenario.app is not None:
            app = scenario.app
            resp = self._service(app.service).put("/admin/faults", json=app.config)
            if resp.status_code != 200:
                raise FaultError(f"{app.service} /admin/faults -> {resp.status_code}: {resp.text}")
            return f"{app.service}: fault config {app.config}"
        if scenario.toxic is not None:
            toxic = scenario.toxic
            self._toxiproxy.add_toxic(
                toxic.proxy, f"{toxic.proxy}_{toxic.type}", toxic.type, toxic.attributes
            )
            return f"toxiproxy {toxic.proxy}: {toxic.type} {toxic.attributes}"
        if scenario.load is not None:
            load = scenario.load
            job = self._k8s.start_load(load.users, load.duration_s)
            return f"job {job}: +{load.users} Locust users for {load.duration_s} s"
        assert scenario.k8s is not None
        fault = scenario.k8s
        if fault.action == "image":
            assert fault.image is not None
            self._k8s.set_image(fault.deployment, fault.image)
            detail = f"image {fault.image}"
        elif fault.action == "env":
            assert fault.env_name is not None and fault.env_value is not None
            self._k8s.set_env(fault.deployment, fault.env_name, fault.env_value)
            detail = f"{fault.env_name}={fault.env_value}"
        elif fault.action == "memory_limit":
            assert fault.memory_limit is not None
            self._k8s.set_memory_limit(fault.deployment, fault.memory_limit)
            detail = f"memory limit {fault.memory_limit}"
        else:
            assert fault.replicas is not None
            self._k8s.scale(fault.deployment, fault.replicas)
            detail = f"replicas {fault.replicas}"
        return f"deployment {fault.deployment}: {detail}"

    def reset(self, wait: bool) -> list[str]:
        """Undo every fault: Deployments first (a service at 0 replicas cannot be reached)."""
        done = []
        stopped = self._k8s.stop_load()
        if stopped:
            done.append(f"load spikes stopped: {stopped}")
        changed = self._k8s.reset()
        done.append(
            f"deployments restored: {', '.join(changed)}" if changed else "deployments: clean"
        )
        if changed and wait:
            self._k8s.wait_ready(changed)
            done.append("rollout finished")
        self._toxiproxy.reset()
        done.append("toxiproxy: all toxics removed")
        for name in SHOPLITE_SERVICES:
            try:
                resp = self._service(name).delete("/admin/faults")
            except httpx.HTTPError as exc:
                done.append(f"{name}: not reachable ({exc!r})")
                continue
            done.append(
                f"{name}: faults cleared"
                if resp.status_code == 204
                else f"{name}: /admin/faults -> {resp.status_code}"
            )
        return done

    def status(self) -> list[str]:
        lines = []
        for name in SHOPLITE_SERVICES:
            try:
                resp = self._service(name).get("/admin/faults")
            except httpx.HTTPError as exc:
                lines.append(f"{name}: not reachable ({exc!r})")
                continue
            if resp.status_code != 200:
                lines.append(f"{name}: /admin/faults -> {resp.status_code}")
                continue
            active = {k: v for k, v in resp.json().items() if v not in (0, 0.0, None)}
            lines.append(f"{name}: {active or 'healthy'}")
        for proxy, info in sorted(self._toxiproxy.proxies().items()):
            toxics = [f"{t['type']} {t['attributes']}" for t in info.get("toxics", [])]
            lines.append(f"toxiproxy {proxy}: {'; '.join(toxics) or 'clean'}")
        return lines


cli = typer.Typer(
    help="Inject and reset ShopLite faults (faults/catalog.yaml).",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
)

Namespace = Annotated[str, typer.Option("--namespace", "-n", help="ShopLite namespace.")]


def _injector(namespace: str) -> Injector:
    api = load_api_client()
    return Injector(
        service=lambda name: service_client(api, namespace, name, SERVICE_PORT),
        toxiproxy=Toxiproxy(client=service_client(api, namespace, "toxiproxy", TOXIPROXY_PORT)),
        k8s=K8sFaults(api, namespace, DEFAULT_RELEASE),
    )


def _fail(message: str) -> None:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


@cli.command("list")
def list_scenarios() -> None:
    """Show every scenario of the catalog."""
    scenarios = load_catalog().scenarios
    width = max(len(s.name) for s in scenarios)
    for s in scenarios:
        typer.echo(f"{s.name:<{width}}  {s.category:<18}  {s.description}")


@cli.command()
def inject(name: str, namespace: Namespace = DEFAULT_NAMESPACE) -> None:
    """Apply one scenario."""
    scenario = load_catalog().get(name)
    if scenario is None:
        _fail(f"unknown scenario {name!r}; see `faults list`")
        return
    try:
        done = _injector(namespace).inject(scenario)
    except (FaultError, ToxiproxyError, httpx.HTTPError) as exc:
        _fail(f"inject {name} failed: {exc}")
        return
    typer.secho(f"injected {name}: {done}", fg=typer.colors.GREEN)
    if scenario.clear_after_s is not None:
        typer.echo(f"clears after {scenario.clear_after_s} s; waiting")
        time.sleep(scenario.clear_after_s)
        reset(namespace)
        return
    typer.echo("undo with: faults reset")


@cli.command()
def reset(
    namespace: Namespace = DEFAULT_NAMESPACE,
    wait: Annotated[bool, typer.Option(help="Wait for restored Deployments.")] = True,
) -> None:
    """Undo every fault: Deployments back to the Helm release, toxics and app faults cleared."""
    try:
        lines = _injector(namespace).reset(wait)
    except (FaultError, ToxiproxyError, httpx.HTTPError) as exc:
        _fail(f"reset failed: {exc}")
        return
    for line in lines:
        typer.echo(line)
    typer.secho("reset done", fg=typer.colors.GREEN)


@cli.command()
def status(namespace: Namespace = DEFAULT_NAMESPACE) -> None:
    """Show active app faults and toxics (Deployment changes: see `kubectl rollout history`)."""
    try:
        lines = _injector(namespace).status()
    except (FaultError, ToxiproxyError, httpx.HTTPError) as exc:
        _fail(f"status failed: {exc}")
        return
    for line in lines:
        typer.echo(line)


def main() -> None:
    cli()
