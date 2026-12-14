# Incident report template

Output of research R1. This is the human-readable shape of the report OpsPilot
produces; task 4.2 turns it into the `IncidentReport` / `Hypothesis` /
`Evidence` Pydantic schema. Sections marked *(human)* are filled in after the
incident, when the report becomes a postmortem draft.

---

## Incident `<id>` — `<one-line summary>`

| Field | Value |
|---|---|
| Status | investigating / mitigated / resolved |
| Severity | SEV1 / SEV2 / SEV3 |
| Alert | `<alert name>` (fingerprint `<hash>`) |
| Fired at | `<UTC timestamp>` |
| Affected services | `<service>, ...` |
| Report generated | `<UTC timestamp>` by OpsPilot `<version>` / model `<model>` |

### Impact

What users experience, quantified from the golden signals, e.g. "5xx ratio on
`orders` 18% (baseline 0.2%) for 7 minutes; p95 latency 2.4 s (baseline 180 ms)".

### Timeline

| Time (UTC) | Event | Source |
|---|---|---|
| 09:02 | Deploy `payments` v1.4.2 | deploy history |
| 09:04 | p95 latency on `orders` crosses 1 s | metrics |
| 09:05 | Alert `OrdersHighLatency` fires | Alertmanager |

### Hypotheses (ranked)

For each hypothesis:

**H1 — `<component>`: `<reason>`** — confidence: high / medium / low

- **Evidence** (every item must be re-checkable):

  | # | Kind | Query / source | Window | Observed | Baseline | Verified |
  |---|---|---|---|---|---|---|
  | E1 | metric | `<PromQL>` | 09:00–09:10 | 2.4 s | 0.18 s | yes / no |
  | E2 | log | `<LogQL>`, 42 matching lines | 09:03–09:08 | `"pool timeout"` x42 | 0 | yes / no |
  | E3 | k8s event | `OOMKilled` on `payments-7d9f` | 09:04 | 3 restarts | 0 | yes / no |

- **Against this hypothesis:** observations that do not fit (keeps the agent honest).
- **Suggested mitigation:** `<allowlisted action>` (e.g. rollback `payments` to v1.4.1).
  Requires approval.

**H2 — ...**

### Checked and ruled out

Hypotheses tested and rejected, with the evidence that ruled them out.

### Suggested action

| Action | Target | Reversible | Status |
|---|---|---|---|
| rollback | `payments` → v1.4.1 | yes | awaiting approval / approved by `<who>` / rejected |

### Investigation cost

Tool calls: `<n>` · LLM tokens in/out: `<n>/<n>` · cost: `$<x>` · duration: `<s>`

---

### Root cause and trigger *(human)*

### Resolution *(human)*

### Action items *(human)*

| Item | Owner | Due |
|---|---|---|

### Lessons learned *(human)*

What went well, what went badly, where we got lucky. Blameless: describe the
system and process, not individuals.
