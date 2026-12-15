# R1 — Incident response and SRE practice

**Question:** what does an on-call engineer do from the moment an alert fires
until the service is healthy again, and where can OpsPilot help without taking
control away from the human?

**Sources:** Google SRE Book, chapters
[Monitoring Distributed Systems](https://sre.google/sre-book/monitoring-distributed-systems/),
[Effective Troubleshooting](https://sre.google/sre-book/effective-troubleshooting/),
[Managing Incidents](https://sre.google/sre-book/managing-incidents/),
[Postmortem Culture](https://sre.google/sre-book/postmortem-culture/).
Notes below are summaries in my own words.

## 1. The incident lifecycle

| Phase | What happens | Typical owner |
|---|---|---|
| Detect | An alert fires on a user-visible symptom | Monitoring |
| Triage | Is it real? How bad? Who needs to know? | On-call |
| Investigate | Form hypotheses, test them against telemetry | On-call (+ OpsPilot) |
| Mitigate | Stop the bleeding: rollback, scale, fail over, disable a feature | On-call decides |
| Resolve | Fix the underlying cause, often later | Owning team |
| Learn | Blameless postmortem, action items | Team |

Two points matter most for OpsPilot:

- **Mitigation comes before root cause.** The book's troubleshooting chapter
  stresses making the system work again first; a full explanation can wait.
  OpsPilot's report therefore pairs each hypothesis with a *suggested
  mitigation*, not just a diagnosis.
- **Troubleshooting is the hypothetico-deductive method:** observe, form
  hypotheses, test them, iterate. The common failure modes the book lists
  (chasing irrelevant symptoms, confusing correlation with causation, holding on
  to a first theory) are exactly what an LLM agent is prone to, which is why
  every OpsPilot hypothesis must carry checkable evidence.

## 2. What to monitor: the four golden signals

For a user-facing service the book recommends, at minimum:

| Signal | Meaning | ShopLite example (PromQL idea) |
|---|---|---|
| Latency | Time to serve a request; track failed requests' latency separately | p95 from `histogram_quantile` over request duration |
| Traffic | Demand on the system | request rate per service |
| Errors | Rate of failing requests (explicit 5xx, wrong content, policy violations) | 5xx ratio |
| Saturation | How "full" the service is; often a leading indicator | DB pool usage, memory vs limit, Redis latency |

Related guidance that shapes week 2 (alert rules):

- **Alert on symptoms, investigate causes.** Pages should fire on what users
  feel (high error rate, slow p95); causes (a pod restarting, a pool exhausted)
  are what you look at while investigating. OpsPilot's alert rules follow this
  split: alerts on golden signals, tools that query causes.
- Every page should be actionable and require human judgement; noisy alerts
  train people to ignore them. Hence `for:` durations and the noise cases
  (load spikes) in the eval set.

## 3. Managing an incident

The book describes a lightweight command structure:

- **Incident Commander** holds the overall picture and assigns work.
- **Operations lead** is the only one changing the system.
- **Communications** keeps stakeholders updated.
- A **live incident document** records state, timeline and decisions as they
  happen.
- Declare an incident early; it is cheaper to stand down than to organise late.

**Mapping to OpsPilot:** OpsPilot is an *investigator*, never the operations
lead. Its report plays the role of the live incident document (what we know,
what we checked, what we suggest). The executor only acts after a human, acting
as the commander, approves an allowlisted action.

## 4. Blameless postmortems

- Written for incidents above a threshold (user impact, data loss, manual
  intervention, long resolution) or on request.
- Focus on contributing causes and system fixes, not on who made a mistake;
  blame makes people hide information.
- Contents: summary, impact, timeline, root cause and trigger, detection,
  resolution, action items with owners, lessons learned.
- Reviewed and shared so other teams learn.

## 5. What this means for OpsPilot

1. Input is a **symptom alert**; output is **ranked causes with evidence**.
2. Each hypothesis carries a **mitigation suggestion**; executing it needs
   approval (non-negotiable rule 2).
3. Evidence is numeric and re-checkable (metric, window, observed value), so a
   reviewer can verify the agent's reasoning the way a postmortem reviewer
   checks a timeline.
4. The report reuses postmortem sections (summary, impact, timeline, root
   cause), so a human can turn it into a postmortem draft.
5. Eval metrics mirror on-call concerns: correct cause (Top-1/Top-3), false
   alarm handling, unsafe action rate, time and cost per incident.

The report template derived from this is in
[docs/templates/incident-report.md](../templates/incident-report.md).
