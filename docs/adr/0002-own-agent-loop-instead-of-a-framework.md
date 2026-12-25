# ADR 0002 — Write the agent loop ourselves instead of using an agent framework

- **Status:** accepted
- **Date:** 2026-12-22
- **Related:** research R8, tasks 3.3, 3.4, 4.0, 4.1, 5.1–5.2

## Context

Week 4 builds the loop that turns an incident into a report: the model calls the
read-only tools of task 3.3, reads the results and finally returns an
`IncidentReport`. The loop has hard requirements that come from the rest of the
plan, not from the model:

- **Hard limits** per incident: at most 12 tool calls, 60 seconds, 25,000 tokens.
  When a limit is reached the loop must stop and still return the best report so far.
- **A trace of every call.** Each tool call is stored in `tool_calls` with an id the
  model cites as evidence; the verifier (task 4.3) checks the report's numbers
  against those rows. Task 3.4 already does this in `ToolRunner`.
- **Replay.** The evaluation (weeks 5–6) replays recorded incidents through
  `SnapshotBackend` with a frozen clock and an LLM cache, and compares models and
  tool sets. Every source of nondeterminism must be under our control.
- **One LLM layer.** Calls go through `LLMClient` (task 0.5), which owns the cache,
  usage and cost log. Tool calling and structured output are added there (task 4.0).
- **Errors are data.** A failing tool goes back to the model as a result, it does not
  end the investigation.

## Options considered

1. **An agent framework** (LangGraph, LlamaIndex agents, the Google ADK, or similar).
   Ready-made loop, tool registry, memory and tracing. But each one brings its own
   model clients and message types, so `LLMClient`'s cache and cost log would have to
   be bridged or duplicated; limits on tokens and wall time, and "stop and return the
   best report", have to be expressed through the framework's hooks; and a replayed
   run depends on framework internals (retries, prompt templates, parallel tool calls)
   that change between versions.
2. **Our own loop** of about 150 lines over `LLMClient` and `ToolRunner`: send
   messages and tool declarations, run the requested calls through `ToolRunner`,
   append the results, repeat until the model answers or a limit is hit.
3. **No loop**: one prompt with all telemetry pre-collected (as RCACopilot's handlers
   do). Simple and cheap, but the model cannot follow a lead, and there is nothing to
   compare in the week 6 ablation of tool designs.

## Decision

**Option 2.** The loop is written in `opspilot/agent/loop.py` (task 4.1) on top of
the pieces that already exist: tool declarations from `tools/registry.py`,
execution and tracing in `tools/runner.py`, model calls through `LLMClient`.

## Consequences

**Positive**

- Every limit, retry and message is in code we read and test; a replay depends only
  on the snapshot, the prompt version and the LLM cache.
- Cost and token accounting stay in one place (`LLMClient`), as do the tool traces
  (`tool_calls`).
- Swapping the model or the tool set for the experiments of week 6 is a parameter,
  not a framework migration.

**Negative / accepted risks**

- We write and maintain what a framework would give for free: message history,
  parallel tool calls, retries on malformed output (task 4.2). The loop is small
  enough that this is cheaper than learning and pinning a framework.
- No built-in tracing UI; `tool_calls` and the usage log are the trace. A
  dashboard, if needed, reads those tables.
- If the project later needs multi-agent orchestration, this decision should be
  revisited.
