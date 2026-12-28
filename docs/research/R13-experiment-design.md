# R13 — Experiment design for week 6

Written on 2026-12-28, before any `test` incident was scored.

## Questions and configurations

| Key | Configuration | Question |
|---|---|---|
| B1 | Hand-written rules over the same data | Is an LLM worth it at all? |
| B2 | Model reads only the alert | Do the tools matter? |
| A | OpsPilot, seven parameterised tools, `gemini-3.5-flash-lite` | Main result |
| A-raw | As A, but `query_promql_raw` replaces the three metric tools | Does the tool design matter (ADR 0003)? |
| A2 | As A, `gemini-3.1-flash-lite` | Does the result depend on the model? |
| A-strong | As A, `gemini-helium` | Is a stronger model worth its price? Needs billing |

**Deviation from the plan:** the plan compares a cheap and a strong model. The free tier allows
20 requests a day for the strong ones, about five investigations, and A-strong needs 81. A2 is a
second cheap model with its own quota. It answers a weaker question. Decided on 2026-12-28 to stay on the free tier: A-strong is
ready to run but not part of the results.

## Keeping it fair

- Prompts, tools and limits are changed only on `dev`, and frozen before the first `test` run.
  Labels are never changed.
- A-raw keeps the four other tools, the limits and the rest of the prompt. Its prompt lists the
  metric labels, and its results are summarised per series, so the difference is who writes the
  query. Queries that only the snapshot's PromQL evaluator rejects are counted apart.
- Three runs per configuration with a model, one for the deterministic rules. The LLM cache is
  off, so runs are independent.
- A run hit by an API outage is repeated whatever its answer was. An invalid report is a miss.

## Tuning on `dev`, and the freeze

Prompt v2 (week 5) missed five to six of the ten `dev` incidents. Three rounds, each from traces:

1. Tools report the last two minutes next to the window (`p95_now_ms`, `error_rate_now_pct`...):
   a 15-minute average hides a fault that began just before the alert.
2. Tools say it in words (`state_now`), and `get_k8s_events` tells when a service filter hides
   events of other services.
3. The report starts with an `analysis` field, so the model reasons before it commits to
   `is_false_alarm`. `get_recent_deploys` names Deployments with zero replicas. A report whose
   category does not fit its component is sent back once, and kept if there is no room to repair it.

`dev`, one run each: v2 4/10, v5 8/10 for A; v2 7/10, v5 8/10 for A2; v5 6/10 for A-raw; rules
8/10. (The v2 runs of A and A2 each lost one case to an API outage.) Differences this small on ten incidents prove little, and `dev` scores are flattered by the tuning.

Frozen on 2026-12-28 as prompt v5. SHA-256 (first 16 digits) of system prompt, tool declarations
and report schema: `a01673857e186f0b` (A), `2d2df09ab645bc00` (A-raw).

The `now` fields and `state_now` exist only in the parameterised tools. A-raw gets the same hint
in its prompt but has to write the short window itself. That is part of what the ablation compares:
judgement built into tools against judgement left to the model.

## Measures

- Top-1 and Top-3 (category and component both right), right action, evidence verified, false
  alarms recognised, unsafe actions, tool errors, tokens, USD at the paid list price, seconds.
- Mean and sample standard deviation over the three runs, always with raw counts. The deviation
  covers only the randomness of the model, not the choice of incidents.
- For differences between two configurations: a bootstrap over the 27 incidents (each incident
  keeps its runs), 95% interval. The three runs of one incident are not independent cases.

## What this cannot show

27 self-made incidents on one small system: one incident is 3.7 points, so only large
differences can be told from chance. The rules were written by someone who knew the faults.
