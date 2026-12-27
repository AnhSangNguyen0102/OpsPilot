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
- The `test` split is locked (`--unlock-test`) until prompts and tools are final.

## First result: dev split, 2026-12-27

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
- With 10 cases one incident is 10 points, and there is one run per case. Task 6.2 adds
  repeated runs with mean and standard deviation.
- B1 was written by someone who knew the list of injected faults, which favours it.
- Four of the ten OpsPilot runs stopped at a tool or token limit rather than by choice.
- Two misses (`inventory-slow-handler`, `orders-db-pool-exhausted`) name the right service but
  the wrong category.
- `gemini-3.5-flash-lite` stands in for the default model, whose free tier allows 20 requests
  a day. It has no price in our table, so cost per incident is not reported.
- Mean time (3.8 s) is left out of the table: some model calls came from the cache.
