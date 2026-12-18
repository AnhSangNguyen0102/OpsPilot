# loadtest

Traffic for experiments (task 2.6): [`locustfile.py`](locustfile.py) makes each user send
about one request per second (60 % new orders, 20 % order reads, 20 % product reads), so
the user count is roughly the request rate.

Locust runs inside the cluster, in its own `loadtest` namespace (Fluent Bit does not ship
its logs into Loki next to ShopLite's):

```powershell
k3d image import locustio/locust:2.48.0 -c opspilot   # after docker pull locustio/locust:2.48.0
kubectl apply -k loadtest          # background load: 6 users, runs until deleted
uv run faults inject load_spike    # +24 users for 2 minutes (5x), the false_alarm scenario
kubectl delete -k loadtest         # stop the background load
```

`faults reset` deletes spike Jobs; the background Deployment stays.

## Measured on k3d (2026-12-18)

15 minutes of background load only (15:50–16:05 UTC, no fault, no spike):

| Signal | Value |
|---|---|
| Requests/s | orders 4.8, inventory 4.8 (incl. reservations from orders), payments 3.6 |
| 5xx | 0 |
| orders p95, worst 1-minute window | 234 ms |
| Container restarts (`shoplite`, `loadtest`) | 0 |
| Alerts firing | none |
| Node memory (`kubectl top nodes`) | 2918 Mi (37 %); the Locust pod uses 44 Mi |

`load_spike` on top: orders went to 24.3 req/s with 0 % 5xx; p95 peaked at 643 ms in the
first minute, under the 800 ms alert threshold, so no alert fired.
