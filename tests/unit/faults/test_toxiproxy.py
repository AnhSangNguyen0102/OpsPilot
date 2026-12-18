import json
from typing import Any

import httpx
import pytest

from faults.toxiproxy import Toxiproxy, ToxiproxyError


class FakeToxiproxy:
    """In-memory stand-in for the Toxiproxy API, enough for the client's calls."""

    def __init__(self) -> None:
        self.toxics: dict[str, list[dict[str, Any]]] = {"redis": [], "postgres": []}
        self.requests: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.requests.append((method, path))
        parts = path.strip("/").split("/")
        if (method, path) == ("GET", "/proxies"):
            return httpx.Response(
                200, json={name: {"name": name, "toxics": t} for name, t in self.toxics.items()}
            )
        if (method, path) == ("POST", "/reset"):
            for toxics in self.toxics.values():
                toxics.clear()
            return httpx.Response(204)
        if parts[0] == "proxies" and parts[1] not in self.toxics:
            return httpx.Response(404, json={"error": "proxy not found"})
        if method == "POST" and len(parts) == 3:
            body = json.loads(request.content)
            self.toxics[parts[1]].append(body)
            return httpx.Response(200, json=body)
        if method == "DELETE" and len(parts) == 4:
            self.toxics[parts[1]] = [t for t in self.toxics[parts[1]] if t["name"] != parts[3]]
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture
def fake() -> FakeToxiproxy:
    return FakeToxiproxy()


@pytest.fixture
def toxiproxy(fake: FakeToxiproxy) -> Toxiproxy:
    return Toxiproxy(
        client=httpx.Client(base_url="http://toxiproxy", transport=httpx.MockTransport(fake))
    )


def test_add_latency_posts_a_downstream_latency_toxic(
    toxiproxy: Toxiproxy, fake: FakeToxiproxy
) -> None:
    name = toxiproxy.add_latency("redis", 1000)

    assert name == "redis_latency"
    assert fake.toxics["redis"] == [
        {
            "name": "redis_latency",
            "type": "latency",
            "stream": "downstream",
            "toxicity": 1.0,
            "attributes": {"latency": 1000, "jitter": 0},
        }
    ]


def test_adding_the_same_toxic_twice_replaces_it(toxiproxy: Toxiproxy, fake: FakeToxiproxy) -> None:
    toxiproxy.add_latency("redis", 1000)
    toxiproxy.add_latency("redis", 2000)

    assert [t["attributes"]["latency"] for t in fake.toxics["redis"]] == [2000]


def test_reset_removes_every_toxic(toxiproxy: Toxiproxy, fake: FakeToxiproxy) -> None:
    toxiproxy.add_latency("redis", 1000)
    toxiproxy.add_timeout("postgres")

    toxiproxy.reset()

    assert fake.toxics == {"redis": [], "postgres": []}


def test_unknown_proxy_raises_with_the_api_message(toxiproxy: Toxiproxy) -> None:
    with pytest.raises(ToxiproxyError, match="404"):
        toxiproxy.add_latency("nope", 100)


def test_unreachable_api_raises_toxiproxy_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = Toxiproxy(
        client=httpx.Client(base_url="http://x", transport=httpx.MockTransport(refuse))
    )

    with pytest.raises(ToxiproxyError, match="cannot reach"):
        client.reset()
