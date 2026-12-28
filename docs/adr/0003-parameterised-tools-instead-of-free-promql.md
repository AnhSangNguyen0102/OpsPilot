# ADR 0003 — Give the agent parameterised tools, not free-form PromQL and LogQL

- **Status:** accepted; the week 6 ablation supports it only in part (see Outcome)
- **Date:** 2026-12-22
- **Related:** research R2, R9, tasks 3.3, 4.3, 6.1

## Context

The agent investigates through Prometheus, Loki and the Kubernetes API. The model
could be given a raw query tool (`query_promql_raw(promql)`) and left to write
queries, or a small set of tools whose queries are fixed and whose arguments are
checked.

What we know before measuring (research note R2):

- In OpenRCA, where the agent gets raw telemetry and writes its own code to query
  it, even the best model fully solved only about one case in nine.
- RCACopilot (handlers) and Cloud-OpsBench (a fixed tool set) both put a layer of
  predefined diagnostics between the model and the data.
- Label values are easy to get wrong (`app` vs `service`, `payments` vs
  `payment-mock`); a wrong label returns an empty result, not an error, and an
  empty series is easily read as "nothing wrong".
- Raw range queries return hundreds of points per series; the evidence verifier
  (task 4.3) needs one number per claim to compare against.

## Options considered

1. **Free-form queries only**: `query_promql_raw`, `query_logql_raw`. Maximal
   flexibility; every query is a chance for a syntax or label error, outputs are
   large, and the numbers a report cites must be dug out of raw series.
2. **Parameterised tools** (plan section 3.5): seven tools such as
   `get_service_golden_signals(service, window_min)` that fill fixed PromQL/LogQL
   templates, check names against `tools/catalog.yaml`, and return a compact JSON
   object with named fields (`error_rate_pct`, `p95_ms`, `restarts`...).
3. **Both at once**: the seven tools plus a raw escape hatch.

## Decision

**Option 2** for the agent, with the catalog rendered into the system prompt.
Option 1 is kept as the **ablation arm** of task 6.1 (`query_promql_raw`), so the
choice is measured instead of assumed.

How the tools are built (task 3.3):

- Arguments are Pydantic models with bounds (`window_min` 1–180) and
  `extra="forbid"`; services, dependency targets and namespaces must be in the
  catalog. A wrong name returns an error listing the valid values, so the model can
  correct itself in the next step.
- Outputs are JSON objects with named, rounded fields and an explicit `note` when
  there is no data ("no requests recorded for this service in the window"), so an
  empty result is never silent.
- Each result is stored verbatim in `tool_calls`; a report's evidence cites the
  `tool_call_id` and the field name, which is what the verifier looks up.
- Logs are grouped into masked patterns with counts, not returned line by line.

## Consequences

**Positive**

- Query syntax and label errors disappear from the agent's failure modes; the ones
  that remain are about choosing tools and interpreting results, which is what the
  evaluation should measure.
- Tool outputs are small and stable, so prompts stay short and evidence checks are
  a field lookup.
- Read-only access is easy to prove: tools only receive a `TelemetryBackend`, and a
  test keeps `opspilot/tools` and `opspilot/agent` from importing the executor.

**Negative / accepted risks**

- The agent can only see what the templates expose. A failure mode outside them
  (a metric no tool reads) is invisible; the catalog and tools grow with the
  incident catalog, and the ablation shows how much this costs.
- The templates encode assumptions about ShopLite's metric and label names
  (`service`, `container` = Deployment name); another system needs its own catalog.
- Seven tools is a guess at the sweet spot; with many more, choosing the tool
  becomes the hard part (open question in R2).

## Outcome of the ablation (2026-12-28, preliminary)

One run each over the 27 `test` incidents, `gemini-3.5-flash-lite`; two more runs are pending.
Numbers: [docs/results/test.md](../results/test.md).

- **Not confirmed: fewer query errors.** The model wrote valid PromQL almost every time (1 failed
  call in 174) once the prompt listed the metric labels.
- **Not shown: better accuracy.** 19/27 against 18/27, far inside the uncertainty.
- **Confirmed: checkable evidence.** 97% of the cited values could be verified, against 56%. A
  named field such as `p95_ms` carries its unit; a bare PromQL result does not.
- **A new risk:** judgement built into a tool can be wrong for everyone who trusts it. `state_now`
  misled the agent on short blips.

The decision stands, for the evidence and the bounded output, no longer for accuracy.
