from typing import Any

import httpx
import pytest
import urllib3
from kubernetes import client as k8s
from urllib3.exceptions import MaxRetryError, NewConnectionError, ReadTimeoutError

from opspilot.kube import ServiceProxyTransport, is_timeout


def _read_timeout() -> ReadTimeoutError:
    return ReadTimeoutError(None, "/x", "Read timed out. (read timeout=10.0)")  # type: ignore[arg-type]


def test_timeouts_are_recognised_even_wrapped_in_max_retry_error() -> None:
    connect_failed = NewConnectionError(None, "refused")  # type: ignore[arg-type]

    assert is_timeout(_read_timeout())
    assert is_timeout(MaxRetryError(None, "/x", _read_timeout()))  # type: ignore[arg-type]
    assert not is_timeout(MaxRetryError(None, "/x", connect_failed))  # type: ignore[arg-type]


class _Api(k8s.ApiClient):
    def __init__(self, error: Exception | None = None) -> None:
        super().__init__(k8s.Configuration(host="https://k8s"))
        self.error = error
        self.urls: list[str] = []

    def call_api(self, method: str, url: str, **kwargs: Any) -> Any:
        self.urls.append(url)
        if self.error is not None:
            raise self.error
        response = urllib3.HTTPResponse(body=b'{"ok": true}', status=200, preload_content=False)
        return k8s.rest.RESTResponse(response)


def _client(api: _Api) -> httpx.Client:
    return httpx.Client(
        base_url="http://loki", transport=ServiceProxyTransport(api, "observability", "loki", 3100)
    )


def test_proxy_path_keeps_the_query_string() -> None:
    api = _Api()

    resp = _client(api).get("/loki/api/v1/query_range", params={"query": '{app="orders"}'})

    assert resp.json() == {"ok": True}
    assert api.urls == [
        "https://k8s/api/v1/namespaces/observability/services/loki:3100/proxy"
        "/loki/api/v1/query_range?query=%7Bapp%3D%22orders%22%7D"
    ]


def test_proxy_timeout_becomes_an_httpx_timeout() -> None:
    api = _Api(MaxRetryError(None, "/x", _read_timeout()))  # type: ignore[arg-type]

    with pytest.raises(httpx.ReadTimeout, match="no answer within 10 s"):
        _client(api).get("/ready")


def test_unreachable_api_server_becomes_a_connect_error() -> None:
    api = _Api(MaxRetryError(None, "/x", NewConnectionError(None, "refused")))  # type: ignore[arg-type]

    with pytest.raises(httpx.ConnectError, match="Kubernetes API unreachable"):
        _client(api).get("/ready")
