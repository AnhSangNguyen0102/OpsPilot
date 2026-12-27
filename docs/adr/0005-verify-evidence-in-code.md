# ADR 0005 — Verify a report's evidence in code, by field lookup with unit normalisation

- **Status:** accepted
- **Date:** 2026-12-25
- **Related:** research R2, R10, tasks 3.4, 4.2, 4.3, metric "evidence verification rate"

## Context

A report persuades its reader with numbers: "15 % of requests fail", "Redis p95 is
1.0 s". A language model can misquote or invent them, and a person on call at night will
not recompute each one. Every tool result is already stored verbatim in `tool_calls`
(task 3.4), so there is something to check against.

A correct claim rarely repeats the stored value character by character: the model
rounds (4096.25 ms becomes 4.1 s) and converts units (15 % becomes 0.15).

## Options considered

1. **Ask a second model** whether the evidence supports the claim. Handles any wording,
   but costs tokens and time, and can be wrong in the same way as the first.
2. **Search the payload for the claimed number.** Needs no field name, but a payload holds
   dozens of numbers: a made-up 15 matches `window_min: 15`.
3. **Look up the named field and compare.** The model must say which call and which field a
   value comes from; code does the rest.

## Decision

**Option 3** (`opspilot/agent/verifier.py`). Every `EvidenceItem` names `tool_call_id`,
`metric_or_field`, `claimed_value` and `unit`. The verdicts:

| Verdict | Meaning |
|---|---|
| `VERIFIED` | The field holds the claimed value. |
| `MISMATCH` | The field holds something else, or the unit cannot belong to it. |
| `UNVERIFIED` | Nothing to compare with: unknown or failed call, unknown field or unit. |

- **Units come from the field name** (`_ms`, `_pct`, `_mib`, `_millicores`), so a tool
  result needs no separate unit data. Claims are converted to the field's unit first.
- **Measured values may differ by 1 %**, enough for three significant digits. Whole-number
  counts (restarts, events) must match exactly.
- **Text** matches when the claim is equal to the field or contained in it, ignoring case.
- **Lists:** `events[0].reason` is taken literally. Without an index, one matching element
  is enough.
- **Consequence for the report:** the confidence of a hypothesis is multiplied by the share
  of its evidence that is `VERIFIED`, and each failure is a warning on the report. The order
  of the hypotheses stays the model's, so the Top-1 metric measures the model alone.

An id that does not exist in the investigation is refused earlier: the agent loop sends the
report back to the model, at most twice (task 4.2).

## Consequences

**Positive**

- Deterministic, free and instant; "evidence verification rate" can be recomputed from the
  database at any time.
- A rejected number comes with the recorded one next to it, so the reader sees how far off
  the claim was.

**Negative / accepted risks**

- It proves that a number was read, not that it supports the conclusion. A true but
  irrelevant value is `VERIFIED`; Top-1 accuracy covers that side.
- Numbers inside free text (`root_cause`, `summary`) are not checked.
- A claim without a list index is easier to satisfy than one with an index.
- New tools must keep the unit suffixes, otherwise a value is compared as a plain number.
