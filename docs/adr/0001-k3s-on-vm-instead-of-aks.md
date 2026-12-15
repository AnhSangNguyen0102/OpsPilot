# ADR 0001 — Run the cloud demo on k3s in one Azure VM, not on AKS

- **Status:** accepted
- **Date:** 2026-12-14
- **Related:** research R15, tasks 0.3, 7.4, 7.5

## Context

OpsPilot needs a real Kubernetes cluster in the cloud for 3–5 live end-to-end
runs (alert → report → approval → rollback) in week 7. Everything else
(development, the 30–40 incident eval) runs locally on k3d or from snapshots.

Constraints, measured in task 0.3 on the Azure for Students subscription
(details in `deploy/terraform/README.md`):

- **Credit-funded.** The budget is the student credit; nothing should run 24/7
  (the project plan rules out an always-on AKS cluster).
- **Region policy.** Only `centralindia`, `malaysiawest`, `indiasouthcentral`,
  `koreacentral` and `uaenorth` are allowed.
- **VM sizes.** Most B-series sizes are `NotAvailableForSubscription`;
  `Standard_B2s_v2` (2 vCPU, 8 GB) works in `koreacentral`.
- **Quota.** 6 regional vCPUs in `koreacentral`.
- The workload is small: 2–3 ShopLite services, PostgreSQL, Redis, Prometheus,
  Loki, Grafana and OpsPilot itself.

## Options considered

1. **AKS** (managed Kubernetes). The control plane is managed for us; worker
   nodes are ordinary VMs billed by the hour. Realistic production setup, but a
   usable cluster adds node pools, a load balancer and public IPs, and is
   heavier to create and destroy for a few short demo sessions. It also
   consumes vCPU quota faster than a single VM.
2. **k3s on one VM**, created with Terraform and installed by cloud-init. One
   resource to pay for, `terraform apply` and `destroy` in about two minutes
   each (measured), and the same Kubernetes API, Helm charts and manifests as
   local k3d (k3d *is* k3s in Docker).
3. **No cloud cluster**: demo only on local k3d. Cheapest, but cannot show
   real Alertmanager → OpsPilot → approval on infrastructure provisioned as
   code, which is part of what the project is meant to demonstrate.

## Decision

Use **option 2**: a single `Standard_B2s_v2` VM in `koreacentral` running k3s,
provisioned by `deploy/terraform`, created only for demo sessions and destroyed
afterwards. Images go to the Azure Container Registry from the same stack; CI
authenticates with OIDC (task 0.4), never with stored secrets.

## Consequences

**Positive**

- Lowest cost and smallest quota footprint; nothing runs between sessions.
- Local (k3d) and cloud (k3s) use the same Kubernetes distribution, so Helm
  charts and RBAC manifests are tested once and reused.
- Full lifecycle in code; a reviewer can reproduce the environment with
  `terraform apply`.

**Negative / accepted risks**

- **Single node, no high availability.** Acceptable for a demo; failure
  scenarios are injected deliberately, not survived.
- **We operate the cluster** (k3s install, upgrades, certificates), which AKS
  would do for us. Mitigated by recreating the VM from scratch each time.
- **Less "enterprise-like"** than AKS. The README will state this trade-off
  explicitly; moving to AKS later only changes the infrastructure layer, not
  OpsPilot, because OpsPilot talks to the Kubernetes API.
- **8 GB RAM is a hard ceiling.** Resource limits in the Helm values are
  required; Tempo stays optional (plan risk table: "machine short of RAM").
- **Remote access is unsolved:** the home ISP rotates its public IP, so an SSH
  rule for a single `/32` does not work reliably. To be decided in task 7.4
  (options: avoid inbound SSH entirely and use `az vm run-command` or a
  pull-based deploy; or a mesh VPN).

## Revisit if

- The demo needs more than about 6 GB of workload memory or a second node.
- The subscription changes (different regions or sizes become available).
- The goal shifts from a demo to showing managed-cluster operations.
