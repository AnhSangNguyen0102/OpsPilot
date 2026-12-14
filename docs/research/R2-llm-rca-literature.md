# R2 — LLM-based root cause analysis: three reference works

**Question:** how do real systems and benchmarks collect diagnostics, predict
root causes with LLMs, and measure success? What should OpsPilot copy, and what
should it avoid?

Figures below are as reported by the authors; I have not reproduced them.

## The three works

| | RCACopilot | OpenRCA | Cloud-OpsBench |
|---|---|---|---|
| Paper | Chen et al., EuroSys 2024 ([arXiv 2305.15778](https://arxiv.org/abs/2305.15778)) | Xu et al., ICLR 2025 ([paper](https://proceedings.iclr.cc/paper_files/paper/2025/file/d29b8d53678015079e1d245c023e49d2-Paper-Conference.pdf), [code](https://github.com/microsoft/OpenRCA)) | Wang et al., 2026 ([arXiv 2603.00468](https://arxiv.org/html/2603.00468v1), [code](https://github.com/edidada/Cloud-OpsBench)) |
| Kind | Production system at Microsoft | Benchmark + baseline agent | Benchmark (reproducible environment) |
| Data | One year of real incidents from a Microsoft email service | 335 failures from 3 enterprise systems, 68 GB+ of logs, metrics and traces | 452 fault cases, 40 root-cause types, on Online Boutique and TrainTicket (Kubernetes) |
| How diagnostics are gathered | **Handlers** matched by alert type run predefined diagnostic steps; built by engineers, refined by on-call | Agent writes and runs **Python code** over raw telemetry files | Agent calls a fixed set of **diagnostic tools** (12 / 10 per system, exposed over MCP) |
| How the cause is predicted | LLM summarises diagnostics, retrieves similar past incidents, predicts a root-cause **category** with an explanation | Agent must name the root-cause elements asked for: **time, component, reason** | Agent must identify the root cause; evaluated on the answer **and the evidence it collected** |
| Headline result | RCA accuracy up to **0.766** | Best agent (RCA-Agent + Claude 3.5) solves only **11.34%** fully | Best joint root-cause accuracy **0.78** (Online Boutique) / **0.68** (TrainTicket) across 11 LLMs |
| Reproducibility | Internal data, not reproducible | Static telemetry dump, replayable | **State snapshots** with cached tool responses; a full run takes seconds on a laptop |

## Key lessons

**From RCACopilot — structure beats free-form.**
Matching an alert to a handler that already knows which diagnostics to collect
narrows the search before the LLM sees anything. Its diagnostic collection had
been in production for years before the LLM part was added: the hard,
valuable part is *getting the right data*. It also found diagnostic output is
often too long, so it has to be condensed before prompting.

**From OpenRCA — raw telemetry plus free-form code is hard.**
With access to everything and the freedom to write any query, even the best
model fully solved about one case in nine. Its RCA-Agent splits work between a
controller (plans: metrics, then traces, then logs) and an executor (writes
code), to avoid pushing all telemetry into one context. Scoring the separate
elements (time, component, reason) gives partial credit and shows *where*
agents fail.

**From Cloud-OpsBench — a right answer is not enough.**
Many correct final answers were not backed by complete evidence (for GPT-5,
about a third of correct cases on Online Boutique). Final-answer accuracy alone
overstates how well an agent actually investigated. Its state-snapshot design
(record the cluster's state and tool responses once, replay deterministically)
is what makes runs cheap and comparable.

## What OpsPilot adopts

| Idea | Source | Where in OpsPilot |
|---|---|---|
| Parameterised tools instead of free-form queries | RCACopilot (handlers), Cloud-OpsBench (tool set) | Task 3.3: 7 tools with a metric/label catalog |
| Test that choice explicitly | OpenRCA's poor free-form result | Task 6.1 ablation: parameterised tools vs free `query_promql` |
| Ordered investigation: golden-signal metrics, then logs, then k8s events and deploys | OpenRCA controller | Agent prompt (task 4.1) |
| Score cause as component + reason | OpenRCA elements | Labels `cause: {component, reason}` (task 5.3) |
| Every claim backed by numerically verifiable evidence | Cloud-OpsBench evidence gap | Evidence schema + verifier (tasks 4.2–4.3), metric "evidence verification rate" |
| Snapshot record & replay with a frozen clock | Cloud-OpsBench state snapshots | `SnapshotBackend` (tasks 5.1–5.2), `TelemetryBackend.now()` |
| Condense tool output before it reaches the model | RCACopilot | Tools return summaries (stats over a window), not raw series |
| Runbook retrieval | RCACopilot (similar past incidents) | Runbook RAG (task 4.4) |

## What OpsPilot does differently or deliberately leaves out

- **Human approval for any action.** None of the three executes mitigations;
  OpsPilot suggests one and only runs it after approval through an allowlist.
- **Small, self-generated dataset.** 30–40 incidents on ShopLite is far smaller
  than these benchmarks; results will be reported with that limit stated and
  with repeated runs (mean and spread), not as a benchmark claim.
- **No fine-tuning and no historical incident corpus**, so RCACopilot's
  "similar past incidents" becomes runbook retrieval.

## Open questions for later tasks

- How many tools before tool choice itself becomes the bottleneck? (task 3.3)
- How strict should the verifier be: exact match, ±1%, or unit-normalised? (task 4.3)
- Is partial credit (component right, reason wrong) worth reporting
  separately from Top-1? (task 5.4)
