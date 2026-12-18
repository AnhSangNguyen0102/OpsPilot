# ShopLite Helm chart

Deploys the four ShopLite services (`orders`, `inventory`, `payments`, `payment-mock`)
plus Postgres and Redis into one namespace. Object names are fixed (`orders`, not
`<release>-orders`) so fault scenarios, tools and runbooks can refer to them directly;
install one release per namespace.

## Run on k3d

From the repo root:

```powershell
k3d cluster create --config deploy/k3d/cluster.yaml
docker build -t shoplite:dev -f shoplite/Dockerfile .
k3d image import shoplite:dev -c opspilot
helm upgrade --install shoplite deploy/helm/shoplite -n shoplite --create-namespace --wait
kubectl get pods -n shoplite
```

Try the order flow:

```powershell
kubectl port-forward -n shoplite svc/orders 8001:8000
Invoke-RestMethod -Method Post -Uri http://localhost:8001/orders -ContentType 'application/json' -Body '{"sku":"SKU-001","quantity":2}'
```

After changing code, rebuild and import the image again, then
`kubectl rollout restart deployment -n shoplite`.

## Notes

- Postgres and Redis keep data in `emptyDir`; a restarted pod starts empty and the
  services reseed the catalog.
- `postgres.password` defaults to a local-only value. Override it with `--set` anywhere else.
- Application pods run as UID 10001 with a read-only root filesystem and no service
  account token.
- `revisionHistoryLimit: 5` keeps old ReplicaSets for `rollback_deploy`.

## Fault injection (task 2.1)

With `faults.enabled: true` (the default) every service serves `/admin/faults`, defined in
`shoplite/common/faults.py`. It has no authentication: the Services are `ClusterIP` and the
chart has no ingress, so only the cluster network and `kubectl port-forward` reach it.

| Field | Effect on each user request |
|---|---|
| `error_rate` (0–1) | That share fails with HTTP 500 and a `ZeroDivisionError` traceback in the log |
| `latency_ms` | Waits this long before the handler runs |
| `leak_kib_per_request` | Keeps this much memory alive until the fault is cleared |
| `db_pool_size` | Shrinks the SQLAlchemy pool to N connections, no overflow, 5 s wait (`orders`, `inventory`) |
| `db_hold_ms` | Each DB connection runs `pg_sleep` first, holding its pool slot |

`PUT` replaces the whole config (fields left out go back to healthy), `DELETE` clears it,
`GET` reads it. Probes, `/metrics` and `/admin` are never faulted or counted.

```powershell
kubectl port-forward -n shoplite svc/orders 8001:8000
Invoke-RestMethod -Method Put -Uri http://localhost:8001/admin/faults -ContentType 'application/json' -Body '{"error_rate":0.5}'
Invoke-RestMethod -Method Delete -Uri http://localhost:8001/admin/faults
```

The config lives in process memory: a pod restart clears it. Measured with docker compose
(2026-12-18): `error_rate` 0.5 gave 58/100 failed orders, visible at once in
`http_requests_total`; `db_pool_size` 2 + `db_hold_ms` 3000 under 15 concurrent orders gave
`QueuePool limit of size 2 overflow 0 reached`; `leak_kib_per_request` 5120 took inventory
from 90 to 190 MiB RSS in 20 requests and back to 90 MiB on `DELETE`.

## Dependency faults with Toxiproxy (task 2.2)

With `toxiproxy.enabled: true` (the default) the services reach Postgres, Redis and
`payment-mock` through Toxiproxy; docker compose does the same. Proxies (names and ports in
`deploy/toxiproxy/toxiproxy.json`, mirrored in `_helpers.tpl`):

| Proxy | Listens on | Upstream | Used by |
|---|---|---|---|
| `postgres` | `toxiproxy:15432` | `postgres:5432` | `orders`, `inventory` |
| `redis` | `toxiproxy:16379` | `redis:6379` | `inventory` (catalog cache) |
| `payment_provider` | `toxiproxy:18000` | `payment-mock:8000` | `payments` |

Add or remove 1000 ms on Redis (`faults/toxiproxy.py` wraps the same API for the CLI of task 2.4):

```powershell
kubectl port-forward -n shoplite svc/toxiproxy 8474:8474
Invoke-RestMethod -Method Post -Uri http://localhost:8474/proxies/redis/toxics -ContentType 'application/json' -Body '{"name":"redis_latency","type":"latency","attributes":{"latency":1000}}'
Invoke-RestMethod -Method Post -Uri http://localhost:8474/reset
```

Every service also exports dependency metrics, the data behind `get_dependency_metrics`:
`dependency_requests_total{service,target,outcome}` (`ok`, `error`, `timeout`,
`pool_timeout`) and `dependency_request_duration_seconds{service,target}` (time to get a
pooled connection included). A failing or slow Redis is logged (`cache read failed`) and
skipped: requests fall back to Postgres instead of failing (Redis timeout 2 s).

Measured on k3d (2026-12-18), 30 orders at 5 concurrent: order p95 205 ms → 1079 ms with
+1000 ms on Redis (inventory → Redis mean 1202 ms), 105 ms after reset. A Redis `timeout`
toxic kept orders at 201 with p95 4.1 s (two 2 s timeouts per request); +2000 ms on the
payment provider gave p95 2.1 s.
