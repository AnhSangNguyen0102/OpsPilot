# Observability stack (k3d / k3s)

Prometheus, Alertmanager and Grafana (kube-prometheus-stack), Loki (single binary,
filesystem storage) and Fluent Bit (log shipper), all in the `observability` namespace.
Every component has tight requests/limits so the stack, ShopLite and OpsPilot fit on the
8 GB VM used in week 7.

| File | What it configures |
|---|---|
| `kube-prometheus-stack.values.yaml` | Prometheus (15 s scrape, 3 d retention), Alertmanager, Grafana with a Loki data source; k3s control-plane scrapes disabled |
| `loki.values.yaml` | Loki `SingleBinary`, no caches/gateway/canary, 72 h retention |
| `fluent-bit.values.yaml` | Ships logs of the `shoplite` and `opspilot` namespaces; Loki labels `namespace`, `app`, `pod`, `container` |
| `dashboards/` | Grafana dashboard "ShopLite - Golden signals" (traffic, 5xx %, p95, in-flight, memory, restarts, error logs) |

## Install

Needs the k3d cluster and ShopLite from `deploy/helm/shoplite/README.md`. From the repo root:

```powershell
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add grafana https://grafana.github.io/helm-charts
helm repo add fluent https://fluent.github.io/helm-charts
helm repo update

helm upgrade --install kps prometheus-community/kube-prometheus-stack --version 96.5.0 -n observability --create-namespace -f deploy/observability/kube-prometheus-stack.values.yaml --wait --timeout 10m
helm upgrade --install loki grafana/loki --version 7.7.0 -n observability -f deploy/observability/loki.values.yaml --wait --timeout 10m
helm upgrade --install fluent-bit fluent/fluent-bit --version 0.59.0 -n observability -f deploy/observability/fluent-bit.values.yaml --wait
kubectl apply -k deploy/observability/dashboards

# Let Prometheus scrape ShopLite (the ServiceMonitor CRD exists now)
helm upgrade --install shoplite deploy/helm/shoplite -n shoplite --set serviceMonitor.enabled=true --wait
```

## Open Grafana

```powershell
kubectl port-forward -n observability svc/kps-grafana 3000:80
```

Then browse to http://localhost:3000 (user `admin`, password `opspilot-local`, local only)
and open **Dashboards → ShopLite - Golden signals**.

Prometheus itself: `kubectl port-forward -n observability svc/kps-kube-prometheus-stack-prometheus 9090:9090`.

## Measured footprint

Measured 2026-12-17 on k3d (k3s v1.35.5, 1 node) after 3 minutes of traffic
(~2 orders/s), with ShopLite and this stack running:

| Scope | Memory |
|---|---|
| Whole node (`kubectl top nodes`, includes k3s itself) | 3242 Mi (41 % of the 7.6 GiB Docker VM) |
| `observability` pods | 925 Mi, of which Grafana 412, Prometheus 284, Loki 143 |
| `shoplite` pods | 261 Mi (each Python service 41-68 Mi) |
| Sum of memory limits: `observability` / `shoplite` | 2832 Mi / 1024 Mi |

That leaves roughly 4 GB of the 8 GB VM for OpsPilot (API, worker, Postgres) in week 7.
Limits raised after measuring: Grafana was OOMKilled at 256 Mi on first login (now 512 Mi),
its two sidecars at 96 Mi (now 192 Mi).

Re-measure with `kubectl top nodes` and `kubectl top pods -A` after changing any limits.
