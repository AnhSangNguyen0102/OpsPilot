# faults

Break ShopLite on purpose, the same way every time, and put it back (tasks 2.3 and 2.4).
Scenarios are listed in [`catalog.yaml`](catalog.yaml); each one names its category and
the action that should fix it, which the eval labels (week 5) start from.

```powershell
uv sync --all-groups          # the "faults" group: kubernetes, typer, pyyaml
uv run faults list
uv run faults inject redis_latency
uv run faults status
uv run faults reset
```

The CLI works on the cluster of the current kubeconfig context (`-n` picks the namespace,
default `shoplite`). It reaches the services' `/admin/faults` and the Toxiproxy API through
the Kubernetes API server's service proxy, so no `kubectl port-forward` is needed.

## Mechanisms

| Key in the catalog | What it does | Code |
|---|---|---|
| `app` | `PUT /admin/faults` on one service: error rate, internal latency, memory leak, DB pool size and hold | `shoplite/common/faults.py` |
| `toxic` | A Toxiproxy toxic (`latency`, `timeout`) on the `redis`, `postgres` or `payment_provider` proxy | `faults/toxiproxy.py` |
| `k8s` | Changes a Deployment like a bad release: `image`, `env`, `memory_limit`, `scale` | `faults/k8s.py` |
| `load` | Extra Locust users for a while, as a Job in the `loadtest` namespace (needs `kubectl apply -k loadtest`) | `faults/k8s.py`, `loadtest/` |

`k8s` changes create a new ReplicaSet revision, so they appear in `kubectl rollout history`
just as a real deploy would.

## Reset

`faults reset` undoes everything, in this order:

1. Spike Jobs in `loadtest` are deleted (the background load stays).
2. Every Deployment gets back the image, env, resources and replicas the Helm release
   declares. The manifest is read from the release Secret (`sh.helm.release.v1.*`), so no
   `helm` binary is needed and changes made by hand are undone too. It waits for the
   rollout unless `--no-wait`.
3. `POST /reset` on Toxiproxy removes every toxic.
4. `DELETE /admin/faults` on each service.

Each `app` fault config is also saved in the pod's `/tmp` emptyDir: it survives a container
restart (an OOMKill does not cure the leak) and goes away with the pod, which is what
`restart_pods` and `rollback_deploy` do. With more than one replica the service proxy
reaches only one pod.

## Measured on k3d (2026-12-18)

20 orders, 4 at a time, sent through the API server proxy after each `inject`:

| Scenario | Orders | p95 | Other signal |
|---|---|---|---|
| (none) | 20 × 201 | ~100 ms | |
| `orders_errors_50` | 9 × 201, 11 × 500 | 71 ms | `ZeroDivisionError` tracebacks |
| `payments_errors_15` | 18 × 201, 2 × 502 | 398 ms | |
| `inventory_slow_handler` | 20 × 201 | 1594 ms | dependency metrics stay fast |
| `redis_latency` | 20 × 201 | 1095 ms | inventory → redis p95 ~1.1 s |
| `payment_provider_timeout` | 20 × 504 | 5095 ms | |
| `postgres_latency` (200 ms) | 20 × 201 | 4951 ms | several round trips per query |
| `orders_db_pool_exhausted` | 20 × 201 | 4104 ms | `QueuePool limit` once load passes 2 in flight for 5 s |
| `orders_bad_image_tag` | 20 × 201 | 94 ms | new pod `ErrImagePull`; the old pod keeps serving |
| `orders_bad_inventory_url` | 20 × 504 | 5070 ms | new revision with the changed env |
| `payments_scaled_to_zero` | 20 × 504 | 5099 ms | no payments pod |
| `inventory_low_memory_limit` | 20 × 201 | 105 ms | new pod restarted 3 times (OOMKilled); the old pod keeps serving |
| `inventory_memory_leak` | 24 × 201, 16 × 502 (40 orders) | | container `OOMKilled`, exit 137, leak still on after restart |

A rolling update with one replica keeps the old pod until the new one is ready, so the
bad-image and low-limit releases show up in events and pod status, not as failed orders.
The kubelet records an OOM kill in the container's `lastState`, not as a Warning event:
`get_k8s_events` (task 3.x) has to read pod status as well.
