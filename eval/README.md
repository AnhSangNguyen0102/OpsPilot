# Evaluation

Record incidents once, replay them as often as needed, and score OpsPilot against two
baselines. Format and reasons: [ADR 0004](../docs/adr/0004-state-snapshots-with-a-frozen-clock.md).

```powershell
uv run python -m eval.record --split dev                    # about 20 minutes per case, needs the k3d cluster
uv run python -m eval.dataset                               # labels and snapshots match one to one
uv run index-runbooks                                       # once, for the agent's runbook search
uv run python -m eval.score --model gemini-3.5-flash-lite   # dev split, no cluster needed
```

- `labels/<id>.yaml` holds the truth. `snapshots/<id>.sqlite` is recorded locally and not in git.
- Runs that a model API outage or quota hit are repeated, whether their answer was right or wrong.
- 37 incidents: 10 `dev`, 27 `test`. All of them come from a real alert on the local cluster.
- The `test` split was opened on 2026-12-28 with prompt v5. Changes made after that need new
  incidents to be measured fairly.

## The experiment matrix (week 6)

Design, written before the first `test` run: [R13](../docs/research/R13-experiment-design.md).

```powershell
uv run python -m eval.replay --split test --unlock-test --runs 3   # asks only for missing answers
uv run python -m eval.report --split test                          # tables and charts, no model
```

The free tier allows 15 requests a minute and 500 a day per model. A run stops after three
outages in a row; the same command continues it. Traces are in `traces/` (local, not in git).

## Result on the test split, 2026-12-28 to 2027-01-01

27 incidents, prompt v5. Full tables and charts: [docs/results/test.md](../docs/results/test.md).
Three runs per configuration, spread over two days because of the daily quota; same code and prompt.

| Configuration | Runs | Top-1 | Right action | Cost per incident |
|---|---|---|---|---|
| B1: hand-written rules | 1 (deterministic) | **88.9%** (24/27) | **77.8%** (21/27) | - |
| A2: OpsPilot, `gemini-3.1-flash-lite` | 3 | 79.0 ± 2.1% (64/81) | 66.7% (54/81) | $0.0048 |
| A: OpsPilot, `gemini-3.5-flash-lite` | 3 | 74.1 ± 3.7% (60/81) | 64.2% (52/81) | $0.0051 |
| A-raw: free PromQL | 3 | 71.6 ± 5.7% (58/81) | 65.4% (53/81) | $0.0060 |
| B2: alert only | 3 | 24.7 ± 2.1% (20/81) | 40.7% (33/81) | $0.0004 |

- **OpsPilot does not beat the rules.** A is 14.8 points behind (95% interval -31 to 0). The
  rules were written by someone who knew the faults, so they are a hard baseline here and would
  not carry over to another system.
- **The tools matter.** With them the same model gains 49 points over the alert alone (+31 to +68).
- **The ablation shows no clear difference** between parameterised tools and free PromQL: +2.5
  points (-6 to +11). Tool errors were rare in both (0/646 and 1/543). What the parameterised
  tools do buy is checkable evidence: 98% verified against 52%. Of the 90 failed checks of A-raw,
  88 are units ("ms" on a bare number), not wrong values.
- **No false alarm was recognised** (0/3 per run), a fault of our own tool: `state_now` looks
  back two minutes and called two blips "slow" that had ended before the alert.
- **No unsafe action was proposed.** The report schema makes one impossible, so this confirms the
  schema and says nothing about the model.
- Why each incident was missed, with values from the traces: last section of the report.
- The two `low-memory-limit` cases are arguable: a release set the limit too low, which A2 calls
  `k8s_config` and the label `resource_oom`. Its explanation and rollback are right. Labels stay.
- **The two models cannot be told apart:** A is 4.9 points behind A2 (-19 to +9), at about the same
  cost.
- A2 is a second cheap model, not a strong one. `gemini-helium` has 20 free requests a day; run
  `--configs a-strong` once billing is on.

## Earlier result: dev split, 2026-12-27, prompt v2

10 incidents, one run each, `gemini-3.5-flash-lite`, prompt v2, nothing tuned on these cases.

| System | Top-1 | Top-3 | Right action | Evidence verified |
|---|---|---|---|---|
| OpsPilot | 50% (5/10) | 50% (5/10) | 60% (6/10) | 100% (22/22) |
| B1: hand-written rules | **80% (8/10)** | **80% (8/10)** | **70% (7/10)** | - |
| B2: LLM reading only the alert | 10% (1/10) | 20% (2/10) | 40% (4/10) | - |

**OpsPilot does not beat the hand-written rules yet.** It does beat the same model without tools.

| Missed incident | Truth | OpsPilot said |
|---|---|---|
| inventory-slow-handler | app_bug / inventory | dependency_latency / inventory |
| load-spike-large | false_alarm | dependency_latency / postgres |
| orders-db-pool-exhausted | db_pool / orders | false_alarm / orders |
| orders-error-blip | false_alarm | app_bug / orders |
| payments-scaled-to-zero | k8s_config / payments | dependency_latency / payment-provider |

How to read this:

- "Evidence verified" means the quoted numbers match the tool results. It does not mean the
  conclusion is right: all five misses quote real numbers.
- With 10 cases one incident is 10 points, and there is one run per case.
- B1 was written by someone who knew the list of injected faults, which favours it.
- Four of the ten OpsPilot runs stopped at a tool or token limit rather than by choice.
- Two misses (`inventory-slow-handler`, `orders-db-pool-exhausted`) name the right service but
  the wrong category.
- `gemini-3.5-flash-lite` stands in for the default model, whose free tier allows 20 requests
  a day. It has no price in our table, so cost per incident is not reported.
- Mean time (3.8 s) is left out of the table: some model calls came from the cache.
