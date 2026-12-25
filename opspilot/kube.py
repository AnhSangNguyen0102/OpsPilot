"""Kubernetes API access shared by OpsPilot and the faults CLI.

`service_client` reaches a ClusterIP Service through the API server's service proxy, so
code running on the host (OpsPilot locally, the faults CLI) can call Prometheus, Loki,
Toxiproxy or /admin/faults without `kubectl port-forward`.
"""

import json

import httpx
import urllib3
from kubernetes import client as k8s
from kubernetes import config as k8s_config
from kubernetes.client.exceptions import ApiException


def is_timeout(exc: urllib3.exceptions.HTTPError) -> bool:
    """True for a urllib3 timeout, also when wrapped in MaxRetryError (retries=0 wraps it).

    NewConnectionError (connection refused) subclasses ConnectTimeoutError in urllib3 but
    means the server is down, not slow.
    """
    reason = exc.reason if isinstance(exc, urllib3.exceptions.MaxRetryError) else exc
    return isinstance(reason, urllib3.exceptions.TimeoutError) and not isinstance(
        reason, urllib3.exceptions.NewConnectionError
    )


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

    A request to http://anything/admin/faults?x=1 goes to
    /api/v1/namespaces/<ns>/services/<service>:<port>/proxy/admin/faults?x=1.
    Request bodies must be JSON.
    """

    def __init__(
        self, api: k8s.ApiClient, namespace: str, service: str, port: int, timeout_s: float = 10
    ) -> None:
        self._api = api
        self._prefix = f"/api/v1/namespaces/{namespace}/services/{service}:{port}/proxy"
        self._timeout_s = timeout_s

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        method, url, headers, payload, _ = self._api.param_serialize(
            method=request.method,
            resource_path=self._prefix + request.url.path,
            query_params=list(request.url.params.multi_items()) or None,
            header_params={"Content-Type": "application/json", "Accept": "application/json"},
            body=body,
            auth_settings=["BearerToken"],
        )
        try:
            resp = self._api.call_api(
                method, url, header_params=headers, body=payload, _request_timeout=self._timeout_s
            )
        except ApiException as exc:
            return httpx.Response(exc.status or 502, content=exc.body or b"", request=request)
        except urllib3.exceptions.HTTPError as exc:
            if is_timeout(exc):
                msg = f"no answer within {self._timeout_s:g} s"
                raise httpx.ReadTimeout(msg, request=request) from exc
            raise httpx.ConnectError(f"Kubernetes API unreachable: {exc}", request=request) from exc
        content: bytes = resp.read() or b""  # type: ignore[no-untyped-call]
        return httpx.Response(resp.status, content=content, request=request)


def service_client(
    api: k8s.ApiClient, namespace: str, service: str, port: int, timeout_s: float = 10
) -> httpx.Client:
    return httpx.Client(
        base_url=f"http://{service}",
        transport=ServiceProxyTransport(api, namespace, service, port, timeout_s),
        timeout=timeout_s,
    )
