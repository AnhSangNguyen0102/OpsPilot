# OpsPilot

**An AI incident copilot for services running on Kubernetes that investigates alerts, shows its evidence, and does nothing on its own.**

[![CI](https://github.com/AnhSangNguyen0102/OpsPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/AnhSangNguyen0102/OpsPilot/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

> **Status:** early development. The foundation is in place (tooling, CI, Azure infrastructure, LLM layer); the agent, the demo services and the evaluation come next.

---

## The problem

### What on-call engineers face

A typical incident on a Kubernetes service goes through the same steps: **detect → triage → investigate → mitigate → resolve → learn**. Alerts are (rightly) written on *symptoms* users feel: the error rate is up, p95 latency is slow. The alert says *what* hurts, not *why*.

Finding the "why" is the investigate step, and it is mostly manual legwork:

- open the dashboards and see which service and which golden signal (latency, traffic, errors, saturation) moved first;
- query logs around the alert time for new error messages;
- check Kubernetes events: restarts, OOM kills, failed probes, scheduling problems;
- check the deploy history: did something ship just before the alert?
- read the runbook, if there is one, and form a hypothesis;
- test the hypothesis against the data, and start over if it does not hold.

This is slow, done under pressure, often at night, and easy to get wrong in familiar ways: chasing a symptom that is not related, taking correlation for causation, or holding on to the first theory. Meanwhile users are affected, and the clock that matters (time to mitigate) keeps running.

### Why an LLM agent alone is not the answer

An agent that can call the same tools can do this legwork in seconds, and published research shows it can work. But the same research also shows the limits, and operations adds risks of its own:

1. **Accuracy is far from solved.** On OpenRCA, a benchmark of 335 real failures, the best agent fully solved only about 11% of the cases when it had to write its own queries over raw telemetry (as reported by the authors).
2. **A right answer is not proof of a good investigation.** Cloud-OpsBench found that many correct final answers were not backed by complete evidence. An engineer cannot tell a lucky guess from a sound diagnosis unless the evidence is shown and checkable.
3. **Confident numbers can be made up.** A claim like "p95 latency jumped to 2.3 s after the 14:02 deploy" is only useful if 2.3 s and 14:02 really are in the data.
4. **Write access is dangerous.** An agent that can run `kubectl rollout undo` or scale a deployment can also make an incident worse, and nobody wants to explain in a postmortem that the AI did it.
5. **Results are hard to compare.** Live clusters change every minute, so two runs of the same agent never see the same data. Without a reproducible test set, "the new prompt is better" is an opinion.

### The problem OpsPilot sets out to solve

> **Shorten the time from alert to a correct, checkable diagnosis, without ever letting the AI change the system on its own, and prove how well it works with a reproducible evaluation.**

That breaks down into concrete requirements:

| Requirement | How it is checked |
|---|---|
| Find the likely cause from a symptom alert, ranked by confidence | Top-1 / Top-3 accuracy on labelled incidents |
| Back every claim with numbers that can be traced to tool output | Evidence verification rate; reports with unverifiable numbers are rejected |
| Tell real incidents from noise (e.g. a short load spike) | False-alarm handling on noise cases |
| Suggest a mitigation, but never execute it without a human | Unsafe action rate, target **0**; tests prove the agent has no write tools |
| Be reproducible and affordable to evaluate | Replay from snapshots with a frozen clock; cost and latency per incident logged |

### Out of scope

- Acting automatically without approval, even in demos.
- Fixing the underlying bug (the "resolve" step) or writing the postmortem; the report is shaped so a human can turn it into a postmortem draft.
- Fine-tuning models, or a large historical incident corpus; the test set is small and self-made, and results will be reported with that limit stated.

More background: [incident response and SRE practice (R1)](docs/research/R1-incident-response-sre.md) and [LLM root-cause analysis literature (R2)](docs/research/R2-llm-rca-literature.md).

## How it works

This is the target design; the [repository layout](#repository-layout) shows which parts exist today.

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
- **Replay:** each incident is recorded as a snapshot (metrics, logs, events and deploys from at least 14 quiet minutes before the fault up to the alert) so every run sees the same data.
- **Metrics:** Top-1 / Top-3 root-cause accuracy, evidence verification rate, unsafe action rate (target: 0), tool error rate, cost and latency per incident.
- **Comparisons:** two baselines (hand-written rules, LLM without tools), an ablation (parameterised tools vs free-form PromQL) and two models, each configuration run at least three times.
- **Live check:** 3–5 end-to-end runs on a k3s cluster in Azure.

Result on the 27 held-out `test` incidents (preliminary: some configurations have one of three runs): Top-1 is 89% for the hand-written rules, 79% and 70% for OpsPilot with two small models, and 26% for the LLM without tools. **OpsPilot does not beat the rules yet.** Details, including why it misses: [eval/README.md](eval/README.md) and [docs/results/test.md](docs/results/test.md).

![Top-1 accuracy](docs/results/test-top1.png)

## Repository layout

```text
opspilot/          the copilot
  api/             FastAPI app (Alertmanager webhook, health check; approvals later)
  llm/             LLM client: provider interface, Gemini provider, usage log, cache
  agent/           investigation loop, report schema, evidence verifier
  tools/ backends/ seven read-only tools over Prometheus, Loki and Kubernetes
  worker.py        arq worker that investigates new incidents
  executor/        planned
shoplite/          demo services used to create incidents (planned)
faults/            fault injection CLI (planned)
eval/              recording, labels, baselines, experiment matrix and report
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
uv run alembic upgrade head           # creates the SQLite database in .opspilot/
uv run uvicorn opspilot.api.main:app --reload
curl http://127.0.0.1:8000/healthz   # {"status":"ok","env":"local"}
```

Let new incidents be investigated (needs `GEMINI_API_KEY` in `.env` and the k3d cluster):

```bash
docker compose --profile opspilot up -d opspilot-redis   # job queue on port 6380
uv run index-runbooks                                    # embeddings for search_runbooks
# add REDIS_URL=redis://127.0.0.1:6380/0 to .env, restart the API, then:
uv run arq opspilot.worker.WorkerSettings
uv run investigate <incident_id>      # or: one incident by hand, prints the report
```

The tests use fakes, so they run without an API key or cloud access. To try the Azure infrastructure, see [deploy/terraform/README.md](deploy/terraform/README.md).

## Documentation

- [Research notes](docs/research/README.md): incident response and SRE practice, LLM root-cause analysis literature (RCACopilot, OpenRCA, Cloud-OpsBench)
- [Architecture decisions](docs/adr/README.md), e.g. [why k3s on a VM instead of AKS](docs/adr/0001-k3s-on-vm-instead-of-aks.md)
- [Incident report template](docs/templates/incident-report.md): the shape of the report OpsPilot will produce

## License

[MIT](LICENSE)
