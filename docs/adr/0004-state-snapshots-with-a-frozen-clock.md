# ADR 0004 — Record the state of an incident, not the tools' answers, and freeze the clock

- **Status:** accepted
- **Date:** 2026-12-25
- **Related:** research R12, tasks 5.1, 5.2, 5.3, metrics Top-1 / Top-3

## Context

Comparing prompts, models and tool designs needs the same incidents again and again. On the
live cluster one case takes about 20 minutes, no two runs see the same numbers, and the
cluster must be up. The agent and its tools already read everything through
`TelemetryBackend`, including the time (`now()`), so a recording can stand in for the
cluster.

## Options considered

1. **Cache the results of tool calls** and replay them. Small and exact, but only answers
   questions that were asked while recording. Another window, another tool or free-form
   PromQL (the week 6 ablation) finds nothing.
2. **Keep a Prometheus and a Loki data directory per incident.** Answers everything, but
   every replay has to start two servers, and Kubernetes state still needs its own format.
3. **Record the state** (raw samples, log lines, events, deploys) in one SQLite file and
   evaluate queries over it in the process.

## Decision

**Option 3** (`opspilot/backends/snapshot.py`, `eval/record.py`).

- **Content:** raw samples of the ShopLite metrics with their own timestamps, log lines of
  level warning and above, Warning events and container failures, the deploy history, and
  the alert. Alertmanager's `startsAt` is the frozen `now()`.
- **Queries:** `opspilot/backends/promql.py` evaluates a subset of PromQL with Prometheus'
  rules (counter resets, extrapolation, bucket interpolation). Anything outside the subset
  is an error the model sees, never an approximate number.
  `tests/integration/test_snapshot_live.py` runs the metric and log tools on a snapshot and
  on the cluster and compares every field.
- **Window:** from the moment the cluster was healthy again after the previous case up to
  the alert; at least 14 quiet minutes, then the fault. The plan said ±15 minutes. Nothing
  after the alert is kept, because with a frozen clock no tool can ask for it.
- **Isolation between cases:** every case starts with a reset and new pods. Events and
  rollouts from before the window are dropped. The current revision of a Deployment must
  stay (it carries image and replicas); if the reset rolled it out, it is dated one day
  back and its predecessor is removed, otherwise each case would show the repair of the
  previous one as a suspicious deploy.
- **Labels** are written before any run and never contain what a run said. The incident id
  names the injected fault, so the agent is given a neutral one.
- **Files** stay out of git, except a few samples.

## Consequences

**Positive**

- An investigation needs neither k3d nor a network (a test blocks sockets); only the model
  call remains, and that has its own cache.
- New tools and free-form queries work on old recordings.

**Negative / accepted risks**

- The evaluator is our own code. A wrong result would favour or hurt every system alike;
  the comparison test covers the queries the tools send, not every query a model may write.
- Staleness markers are not in the API's answer. A series counts as ended when it has had no
  sample for 50 s, so for a few scrapes a deleted pod may look alive.
- Kubernetes state is read a few seconds after the alert, not at it.
- Queries over more than the recorded window see less than the live system would: the hour
  before the incident holds only the quiet minutes.
- Info and debug log lines are missing; `search_error_logs` does not read them.
- Recording is slow, about 20 minutes per case, but happens once.
