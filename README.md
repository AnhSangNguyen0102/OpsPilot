# OpsPilot

**An AI incident copilot for services running on Kubernetes that investigates alerts, shows its evidence, and does nothing on its own.**

[![CI](https://github.com/AnhSangNguyen0102/OpsPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/AnhSangNguyen0102/OpsPilot/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

> **Status:** early development. The foundation is in place (tooling, CI, Azure infrastructure, LLM layer); the agent, the demo services and the evaluation come next. See [Roadmap](#roadmap).

---

## Why

When an alert fires, the on-call engineer spends most of the time *finding* the cause: jumping between dashboards, logs, Kubernetes events and the deploy history. LLM agents can do that legwork quickly, but two things make them hard to trust in operations:

1. **They sound confident when they are wrong.** A claim like "p95 latency jumped to 2.3 s after the 14:02 deploy" is only useful if it can be checked.
2. **They should not touch production.** An agent that can run `kubectl` can also make an incident worse.

OpsPilot is built around those two problems.

## How it works

This is the target design; the [roadmap](#roadmap) shows which parts exist today.

```mermaid
flowchart LR
    A["Alert<br/><small>Prometheus / Alertmanager</small>"] --> B["Investigation agent<br/><small>read-only tools</small>"]
    B --> C["Incident report<br/><small>ranked hypotheses + evidence</small>"]
    C --> D["Evidence verifier<br/><small>numbers checked against data</small>"]
    D --> E{"Human<br/>approval"}
    E -- approve --> F["Executor<br/><small>allowlisted action only</small>"]
    E -- reject --> G["Audit log"]
    F --> G
```

1. **Alert in.** An alert from Prometheus opens an incident (deduplicated by fingerprint).
2. **Investigate.** The agent calls **read-only** tools: metrics (PromQL), logs (LogQL), Kubernetes events, deploy history and runbooks. Every tool call is logged with its parameters and the exact data it returned.
3. **Report.** The output is a structured report: ranked hypotheses, each backed by evidence that quotes concrete numbers.
4. **Verify.** A verifier re-reads the logged tool results and rejects any number that does not match the data (with unit normalisation).
5. **Approve.** If the report suggests an action (rollback, scale, restart), a human must approve it. Only then does a separate executor run it, and only if the action is on an allowlist.

## Design principles

| Principle | What it means in the code |
|---|---|
| The agent has no write access | Write actions live only in `opspilot/executor/`, behind an allowlist and an explicit approval; tests prove the agent's toolset is read-only. |
| Every claim is checkable | Evidence must reference a logged tool result; the verifier compares the numbers. |
| Evaluation is reproducible | Tools read telemetry through a `TelemetryBackend` interface with two implementations: **live** (Prometheus, Loki, Kubernetes) and **snapshot** (recorded incidents, frozen clock). The same agent code runs on both, so results can be replayed exactly. |
| Costs are visible | Every LLM call is logged with tokens, estimated cost and latency, and cached by request hash. |
| No secrets in the repo | Config comes from environment variables; CI logs in to Azure with OIDC (no stored client secret); Gitleaks runs on every push. |

## Evaluation plan

The goal is to measure OpsPilot honestly, not just demo it:

- **Test set:** 30–40 labelled incidents created on a small demo shop (**ShopLite**, a few FastAPI services with PostgreSQL and Redis) using application faults, network faults (Toxiproxy) and Kubernetes faults, plus "noise" cases that should *not* be blamed on a cause.
- **Replay:** each incident is recorded as a snapshot (±15 minutes of metrics, logs, events and deploys) so every run sees the same data.
- **Metrics:** Top-1 / Top-3 root-cause accuracy, evidence verification rate, unsafe action rate (target: 0), tool error rate, cost and latency per incident.
- **Comparisons:** two baselines (hand-written rules, LLM without tools), an ablation (parameterised tools vs free-form PromQL) and two models, each configuration run at least three times.
- **Live check:** 3–5 end-to-end runs on a k3s cluster in Azure.

Results will be published here, including the cases it gets wrong.

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| Week 0 | Repo, CI, Azure via Terraform, GitHub OIDC, LLM layer, research notes | ✅ done |
| Week 1 | ShopLite services, metrics and JSON logs, Prometheus / Loki / Grafana on k3d | ⏳ next |
| Week 2 | Fault injection CLI, alert rules, load tests | planned |
| Week 3 | Alert API, telemetry backends, read-only tools | planned |
| Week 4 | Agent loop, report schema, evidence verifier, runbook search | planned |
| Week 5–6 | Snapshot record & replay, scoring, experiments, error analysis | planned |
| Week 7 | Executor with allowlist and approval, Azure deployment | planned |
| Week 8 | Results, write-up, teardown | planned |

The detailed plan (in Vietnamese) is in [docs/project-plan.md](docs/project-plan.md).

## Repository layout

```text
opspilot/          the copilot
  api/             FastAPI app (health check today; alerts, incidents, approvals later)
  llm/             LLM client: provider interface, Gemini provider, usage log, cache
  agent/ tools/ backends/ executor/   planned (see roadmap)
shoplite/          demo services used to create incidents (planned)
faults/            fault injection CLI (planned)
eval/              record, replay and scoring (planned)
loadtest/          Locust scenarios (planned)
deploy/terraform/  Azure VM + container registry, and the GitHub OIDC trust
docs/              research notes, ADRs, templates, runbooks, project plan
tests/             unit and integration tests (no real LLM or cloud calls)
```

## Tech stack

Python 3.12 · uv · FastAPI · Pydantic v2 · Gemini (behind a provider interface) · SQLite · pytest · ruff · mypy (strict) · Terraform (azurerm) · GitHub Actions with OIDC · k3d locally, k3s on an Azure VM for the cloud demo.

## Getting started

Requirements: [uv](https://docs.astral.sh/uv/) and `make`.

```bash
git clone https://github.com/AnhSangNguyen0102/OpsPilot.git
cd OpsPilot
make install            # creates .venv with Python 3.12 and all dependencies
cp .env.example .env    # optional: add a Gemini API key for real LLM calls
make check              # ruff + mypy + pytest
```

Run the API locally:

```bash
uv run uvicorn opspilot.api.main:app --reload
curl http://127.0.0.1:8000/healthz   # {"status":"ok","env":"local"}
```

The tests use fakes, so they run without an API key or cloud access. To try the Azure infrastructure, see [deploy/terraform/README.md](deploy/terraform/README.md).

## Documentation

- [Research notes](docs/research/README.md): incident response and SRE practice, LLM root-cause analysis literature (RCACopilot, OpenRCA, Cloud-OpsBench)
- [Architecture decisions](docs/adr/README.md), e.g. [why k3s on a VM instead of AKS](docs/adr/0001-k3s-on-vm-instead-of-aks.md)
- [Incident report template](docs/templates/incident-report.md): the shape of the report OpsPilot will produce

## License

[MIT](LICENSE)
