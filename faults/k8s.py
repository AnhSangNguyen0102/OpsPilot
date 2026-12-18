"""Kubernetes-level faults (task 2.3) and access to in-cluster HTTP APIs.

Faults change a ShopLite Deployment the way a bad release would: a wrong image tag, a wrong
environment variable, a memory limit too low, zero replicas. Each change creates a new
ReplicaSet revision, so it shows up in the deploy history the agent reads.

`reset` puts every Deployment back to what the Helm release declares. It reads the release
manifest from the Helm release Secret, so it needs no helm binary and undoes any mix of
faults, including changes made by hand.
"""

import base64
import gzip
import json
import time
from typing import Any

import httpx
import urllib3
import yaml
from kubernetes import client as k8s
from kubernetes import config as k8s_config
from kubernetes.client.exceptions import ApiException

DEFAULT_NAMESPACE = "shoplite"
DEFAULT_RELEASE = "shoplite"
# Where loadtest/ (kubectl apply -k loadtest) puts Locust and its locustfile ConfigMap.
LOADTEST_NAMESPACE = "loadtest"
LOCUST_IMAGE = "locustio/locust:2.48.0"
SPIKE_LABEL = "opspilot.dev/load"

# The fields a fault may change. reset restores exactly these.
CONTAINER_FIELDS = ("image", "env", "resources")


class FaultError(RuntimeError):
    pass


def load_api_client() -> k8s.ApiClient:
    """ApiClient from the current kubeconfig context, or the in-cluster service account."""
    configuration = k8s.Configuration()
    try:
        k8s_config.load_kube_config(client_configuration=configuration)  # type: ignore[no-untyped-call]
    except k8s_config.ConfigException:
        k8s_config.load_incluster_config(client_configuration=configuration)  # type: ignore[no-untyped-call]
    # k3d writes https://0.0.0.0:<port>; kubectl copes, but Windows refuses to connect to
    # 0.0.0.0 from Python. The API server certificate also covers 127.0.0.1.
    configuration.host = configuration.host.replace("//0.0.0.0:", "//127.0.0.1:")
    # Fail fast instead of urllib3's default retries when the cluster is down.
    configuration.retries = 0
    return k8s.ApiClient(configuration)


class ServiceProxyTransport(httpx.BaseTransport):
    """httpx transport that reaches a ClusterIP Service through the API server's proxy.

    Lets the CLI call /admin/faults and the Toxiproxy API without `kubectl port-forward`:
    a request to http://anything/admin/faults goes to
    /api/v1/namespaces/<ns>/services/<service>:<port>/proxy/admin/faults.
    """

    def __init__(self, api: k8s.ApiClient, namespace: str, service: str, port: int) -> None:
        self._api = api
        self._prefix = f"/api/v1/namespaces/{namespace}/services/{service}:{port}/proxy"

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        method, url, headers, payload, _ = self._api.param_serialize(
            method=request.method,
            resource_path=self._prefix + request.url.path,
            header_params={"Content-Type": "application/json", "Accept": "application/json"},
            body=body,
            auth_settings=["BearerToken"],
        )
        try:
            resp = self._api.call_api(
                method, url, header_params=headers, body=payload, _request_timeout=10
            )
        except ApiException as exc:
            return httpx.Response(exc.status or 502, content=exc.body or b"", request=request)
        except urllib3.exceptions.HTTPError as exc:
            raise httpx.ConnectError(f"Kubernetes API unreachable: {exc}", request=request) from exc
        content: bytes = resp.read() or b""  # type: ignore[no-untyped-call]
        return httpx.Response(resp.status, content=content, request=request)


def service_client(api: k8s.ApiClient, namespace: str, service: str, port: int) -> httpx.Client:
    return httpx.Client(
        base_url=f"http://{service}",
        transport=ServiceProxyTransport(api, namespace, service, port),
        timeout=10.0,
    )


def _container(deployment: dict[str, Any], name: str | None = None) -> dict[str, Any]:
    containers: list[dict[str, Any]] = deployment["spec"]["template"]["spec"]["containers"]
    if name is None:
        return containers[0]
    for container in containers:
        if container["name"] == name:
            return container
    raise FaultError(f"deployment has no container {name}")


def decode_helm_release(secret_data: str) -> dict[str, Any]:
    """Decode the `release` field of a Helm 3 release Secret (base64 of gzipped JSON)."""
    raw = gzip.decompress(base64.b64decode(base64.b64decode(secret_data)))
    release: dict[str, Any] = json.loads(raw)
    return release


class K8sFaults:
    def __init__(
        self,
        api: k8s.ApiClient,
        namespace: str = DEFAULT_NAMESPACE,
        release: str = DEFAULT_RELEASE,
        apps: k8s.AppsV1Api | None = None,
        core: k8s.CoreV1Api | None = None,
        batch: k8s.BatchV1Api | None = None,
    ) -> None:
        self._api = api
        self._apps = apps or k8s.AppsV1Api(api)
        self._core = core or k8s.CoreV1Api(api)
        self._batch = batch or k8s.BatchV1Api(api)
        self.namespace = namespace
        self.release = release

    # --- reading and writing Deployments as plain dicts ---

    def _get(self, name: str) -> dict[str, Any]:
        try:
            obj = self._apps.read_namespaced_deployment(name, self.namespace)
        except ApiException as exc:
            raise FaultError(f"deployment {self.namespace}/{name}: {exc.reason}") from exc
        except urllib3.exceptions.HTTPError as exc:
            raise FaultError(f"Kubernetes API unreachable: {exc}") from exc
        result: dict[str, Any] = self._api.sanitize_for_serialization(obj)  # type: ignore[no-untyped-call]
        return result

    def _replace(self, deployment: dict[str, Any]) -> None:
        name = deployment["metadata"]["name"]
        # The client takes a plain dict as the body; its type hints only know V1Deployment.
        self._apps.replace_namespaced_deployment(name, self.namespace, deployment)  # type: ignore[arg-type]

    def _change_container(self, name: str, field: str, value: Any) -> None:
        deployment = self._get(name)
        _container(deployment, name)[field] = value
        self._replace(deployment)

    # --- faults ---

    def set_image(self, deployment: str, image: str) -> None:
        self._change_container(deployment, "image", image)

    def set_env(self, deployment: str, env_name: str, value: str) -> None:
        obj = self._get(deployment)
        container = _container(obj, deployment)
        env = [e for e in container.get("env") or [] if e["name"] != env_name]
        container["env"] = [*env, {"name": env_name, "value": value}]
        self._replace(obj)

    def set_memory_limit(self, deployment: str, limit: str) -> None:
        obj = self._get(deployment)
        resources = _container(obj, deployment).setdefault("resources", {})
        resources.setdefault("limits", {})["memory"] = limit
        # A request above the limit is rejected by the API server.
        requests = resources.setdefault("requests", {})
        requests["memory"] = limit
        self._replace(obj)

    def scale(self, deployment: str, replicas: int) -> None:
        self._apps.patch_namespaced_deployment_scale(
            deployment, self.namespace, {"spec": {"replicas": replicas}}
        )

    def start_load(self, users: int, duration_s: int) -> str:
        """Run extra Locust users against orders for `duration_s`, as a Job; return its name.

        Uses the locustfile ConfigMap that `kubectl apply -k loadtest` creates.
        """
        args = [
            "-f", "/mnt/locust/locustfile.py",
            "--host", f"http://orders.{self.namespace}:8000",
            "--headless", "--only-summary",
            "--users", str(users), "--spawn-rate", str(users),
            "--run-time", f"{duration_s}s",
            # Failed requests are what the spike may cause, not a reason to fail the Job.
            "--exit-code-on-error", "0",
        ]  # fmt: skip
        job = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"generateName": "locust-spike-", "labels": {SPIKE_LABEL: "spike"}},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": duration_s + 120,
                "ttlSecondsAfterFinished": 600,
                "template": {
                    "metadata": {"labels": {SPIKE_LABEL: "spike"}},
                    "spec": {
                        "restartPolicy": "Never",
                        "automountServiceAccountToken": False,
                        "containers": [
                            {
                                "name": "locust",
                                "image": LOCUST_IMAGE,
                                "args": args,
                                "env": [
                                    {
                                        "name": "INVENTORY_URL",
                                        "value": f"http://inventory.{self.namespace}:8000",
                                    }
                                ],
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "64Mi"},
                                    "limits": {"cpu": "1", "memory": "256Mi"},
                                },
                                "volumeMounts": [
                                    {"name": "locustfile", "mountPath": "/mnt/locust"}
                                ],
                            }
                        ],
                        "volumes": [{"name": "locustfile", "configMap": {"name": "locustfile"}}],
                    },
                },
            },
        }
        try:
            created = self._batch.create_namespaced_job(LOADTEST_NAMESPACE, job)  # type: ignore[arg-type]
        except ApiException as exc:
            raise FaultError(
                f"cannot start load in namespace {LOADTEST_NAMESPACE} ({exc.reason}); "
                "run `kubectl apply -k loadtest` first"
            ) from exc
        assert created.metadata is not None and created.metadata.name is not None
        return created.metadata.name

    def stop_load(self) -> int:
        """Delete every spike Job (and its pods); return how many there were."""
        try:
            jobs = self._batch.list_namespaced_job(
                LOADTEST_NAMESPACE, label_selector=f"{SPIKE_LABEL}=spike"
            ).items
        except ApiException as exc:
            if exc.status == 404:
                return 0
            raise
        for job in jobs:
            assert job.metadata is not None and job.metadata.name is not None
            self._batch.delete_namespaced_job(
                job.metadata.name, LOADTEST_NAMESPACE, propagation_policy="Background"
            )
        return len(jobs)

    # --- reset ---

    def declared_deployments(self) -> dict[str, dict[str, Any]]:
        """Deployments of the deployed Helm release, by name, as the chart rendered them."""
        secrets = self._core.list_namespaced_secret(
            self.namespace, label_selector=f"owner=helm,name={self.release},status=deployed"
        ).items
        if not secrets:
            raise FaultError(f"no deployed Helm release {self.release} in {self.namespace}")
        data = secrets[0].data or {}
        release = decode_helm_release(str(data["release"]))
        return {
            doc["metadata"]["name"]: doc
            for doc in yaml.safe_load_all(release["manifest"])
            if doc and doc.get("kind") == "Deployment"
        }

    def reset(self) -> list[str]:
        """Restore image, env, resources and replicas of every Deployment; return the changed."""
        changed = []
        for name, declared in self.declared_deployments().items():
            live = self._get(name)
            before = json.dumps(live, sort_keys=True)
            for want in declared["spec"]["template"]["spec"]["containers"]:
                have = _container(live, want["name"])
                for field in CONTAINER_FIELDS:
                    if field in want:
                        have[field] = want[field]
                    else:
                        have.pop(field, None)
            live["spec"]["replicas"] = declared["spec"].get("replicas", 1)
            if json.dumps(live, sort_keys=True) != before:
                self._replace(live)
                changed.append(name)
        return changed

    def wait_ready(self, names: list[str], timeout_s: float = 180.0) -> None:
        """Block until each Deployment has rolled out its latest spec, or raise."""
        deadline = time.monotonic() + timeout_s
        pending = set(names)
        while pending:
            for name in sorted(pending):
                obj = self._get(name)
                want = obj["spec"].get("replicas", 1)
                status = obj.get("status", {})
                if (
                    status.get("observedGeneration", 0) >= obj["metadata"]["generation"]
                    and status.get("updatedReplicas", 0) == want
                    and status.get("availableReplicas", 0) == want
                    and status.get("replicas", 0) == want
                ):
                    pending.discard(name)
            if pending and time.monotonic() > deadline:
                raise FaultError(f"not ready after {timeout_s:.0f} s: {', '.join(sorted(pending))}")
            if pending:
                time.sleep(2)
