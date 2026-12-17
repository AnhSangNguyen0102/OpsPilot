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
