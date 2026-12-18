"""Small client for the Toxiproxy HTTP API (task 2.2).

Toxiproxy sits between ShopLite and Postgres / Redis / the payment provider; the proxy
names are in deploy/toxiproxy/toxiproxy.json. A "toxic" is a fault on one proxy: latency
adds delay to the data flowing back, timeout stops data and closes the connection later.
API reference: https://github.com/Shopify/toxiproxy#http-api
"""

from typing import Any, Literal

import httpx

DEFAULT_URL = "http://localhost:8474"

Stream = Literal["upstream", "downstream"]


class ToxiproxyError(RuntimeError):
    pass


class Toxiproxy:
    def __init__(self, base_url: str = DEFAULT_URL, client: httpx.Client | None = None) -> None:
        self._client = client or httpx.Client(base_url=base_url, timeout=5.0)

    def _call(self, method: str, path: str, json: Any = None) -> Any:
        try:
            resp = self._client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise ToxiproxyError(f"cannot reach Toxiproxy: {exc!r}") from exc
        if resp.status_code >= 400:
            raise ToxiproxyError(f"{method} {path} -> {resp.status_code}: {resp.text.strip()}")
        return resp.json() if resp.content else None

    def proxies(self) -> dict[str, Any]:
        """Every proxy by name, with its toxics."""
        result: dict[str, Any] = self._call("GET", "/proxies")
        return result

    def add_toxic(
        self,
        proxy: str,
        name: str,
        kind: str,
        attributes: dict[str, int],
        stream: Stream = "downstream",
    ) -> None:
        """Add a toxic, replacing any toxic of the same name on that proxy."""
        existing = {t["name"] for t in self.proxies().get(proxy, {}).get("toxics", [])}
        if name in existing:
            self.remove_toxic(proxy, name)
        self._call(
            "POST",
            f"/proxies/{proxy}/toxics",
            {
                "name": name,
                "type": kind,
                "stream": stream,
                "toxicity": 1.0,
                "attributes": attributes,
            },
        )

    def add_latency(self, proxy: str, latency_ms: int, jitter_ms: int = 0) -> str:
        name = f"{proxy}_latency"
        self.add_toxic(proxy, name, "latency", {"latency": latency_ms, "jitter": jitter_ms})
        return name

    def add_timeout(self, proxy: str, timeout_ms: int = 0) -> str:
        """Stop all data; close the connection after `timeout_ms` (0 = never)."""
        name = f"{proxy}_timeout"
        self.add_toxic(proxy, name, "timeout", {"timeout": timeout_ms})
        return name

    def remove_toxic(self, proxy: str, name: str) -> None:
        self._call("DELETE", f"/proxies/{proxy}/toxics/{name}")

    def reset(self) -> None:
        """Remove every toxic and re-enable every proxy."""
        self._call("POST", "/reset")
