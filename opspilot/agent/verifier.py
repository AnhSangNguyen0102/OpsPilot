"""Check a report's evidence against the recorded tool results (plan section 3.6, ADR 0005).

For every EvidenceItem: find the tool call, find the field in its payload, bring both
values to the same unit, compare. No model is involved.

- VERIFIED: the value is in the payload (numbers within 1 %, counts exactly).
- MISMATCH: the field is there with another value, or the unit cannot belong to it.
- UNVERIFIED: nothing to compare with: unknown call, unknown field, unknown unit.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from opspilot.agent.schema import EvidenceItem, IncidentReport

Verdict = Literal["VERIFIED", "MISMATCH", "UNVERIFIED"]

# Relative error allowed on measured values; rounding "4096.3 ms" to "4.1 s" costs 0.1 %.
TOLERANCE = 0.01
_MIB = 1024 * 1024
_MIN_TEXT_CHARS = 3

# unit -> (dimension, factor to the dimension's base unit).
# Bases: ms, %, MiB, millicores, requests per second, plain number. A unit that is not listed
# is accepted on a plain number: it names what was counted ("restarts", "failed pulls").
_UNITS: dict[str, tuple[str, float]] = {
    **dict.fromkeys(("ms", "millisecond", "milliseconds"), ("time", 1.0)),
    **dict.fromkeys(("s", "sec", "second", "seconds"), ("time", 1000.0)),
    **dict.fromkeys(("us", "µs"), ("time", 0.001)),
    **dict.fromkeys(("min", "minute", "minutes"), ("time", 60_000.0)),
    **dict.fromkeys(("%", "pct", "percent"), ("share", 1.0)),
    **dict.fromkeys(("ratio", "fraction"), ("share", 100.0)),
    **dict.fromkeys(("b", "byte", "bytes"), ("memory", 1 / _MIB)),
    **dict.fromkeys(("kib", "ki"), ("memory", 1 / 1024)),
    **dict.fromkeys(("mib", "mi"), ("memory", 1.0)),
    **dict.fromkeys(("gib", "gi"), ("memory", 1024.0)),
    "kb": ("memory", 1e3 / _MIB),
    "mb": ("memory", 1e6 / _MIB),
    "gb": ("memory", 1e9 / _MIB),
    **dict.fromkeys(("m", "millicore", "millicores"), ("cpu", 1.0)),
    **dict.fromkeys(("core", "cores"), ("cpu", 1000.0)),
    **dict.fromkeys(
        ("rps", "req/s", "requests/s", "calls/s", "/s", "requests per second"), ("rate", 1.0)
    ),
    **dict.fromkeys(("req/min", "requests/min", "calls/min", "/min"), ("rate", 1 / 60)),
    **dict.fromkeys(("count", "number", "times", "score"), ("number", 1.0)),
}


def _dimension_of_field(name: str) -> str:
    """Tool results carry the unit in the field name (opspilot/tools)."""
    if name.endswith("_ms"):
        return "time"
    if name.endswith("_min"):
        return "minutes"
    if name.endswith("_pct"):
        return "share"
    if name.endswith("_mib"):
        return "memory"
    if name.endswith("_millicores"):
        return "cpu"
    if name in {"rps_avg", "rps_peak", "rps_now", "call_rate"}:
        return "rate"
    return "number"


class EvidenceCheck(BaseModel):
    hypothesis_rank: int
    tool_call_id: str
    metric_or_field: str
    claimed: str
    actual: str | None
    verdict: Verdict
    reason: str = ""


class Verification(BaseModel):
    checks: list[EvidenceCheck]
    warnings: list[str]

    @property
    def verified_count(self) -> int:
        return sum(c.verdict == "VERIFIED" for c in self.checks)


@dataclass(frozen=True)
class RecordedCall:
    """The part of a tool_calls row the verifier needs."""

    status: str
    payload: Any


_MISSING = object()


def _by_path(payload: Any, path: str) -> Any:
    """`events[0].reason` or `events.0.reason`; _MISSING when the path leads nowhere."""
    node = payload
    for key in re.findall(r"[^.\[\]]+", path):
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and key.isdigit() and int(key) < len(node):
            node = node[int(key)]
        else:
            return _MISSING
    return node


def _by_name(payload: Any, name: str) -> list[Any]:
    """Every value stored under `name`, at any depth."""
    if isinstance(payload, dict):
        found = [payload[name]] if name in payload else []
        return found + [v for child in payload.values() for v in _by_name(child, name)]
    if isinstance(payload, list):
        return [v for child in payload for v in _by_name(child, name)]
    return []


def _candidates(payload: Any, path: str) -> list[Any]:
    """Values the claim may refer to.

    A path that names one place gives one candidate. Without an index ("count",
    "patterns.count") every element of the list qualifies.
    """
    exact = _by_path(payload, path)
    if exact is not _MISSING:
        return [exact]
    if re.search(r"\d", path) and re.search(r"[\[.]\d", path):
        return []  # an index was given and it does not exist
    keys = re.findall(r"[^.\[\]]+", path)
    nodes = [payload]
    for key in keys:
        nodes = [v for node in nodes for v in _by_name(node, key)]
    return nodes


def _number(value: float | str) -> tuple[float, str] | None:
    """(number, unit written behind it): "4.1 s" -> (4.1, "s"); None for text."""
    if isinstance(value, (int, float)):
        return float(value), ""
    match = re.fullmatch(r"\s*([-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s*(\D{0,20})", value, re.I)
    return (float(match[1]), match[2].strip()) if match else None


def _normal(text: str) -> str:
    return " ".join(text.casefold().split())


def _compare_text(claimed: str, actual: Any) -> tuple[Verdict, str]:
    if isinstance(actual, (dict, list)):
        return "UNVERIFIED", "the field is not a single value"
    said = _normal(claimed)
    if actual is None:
        same = said in {"null", "none"}
    elif isinstance(actual, bool):
        same = said == str(actual).casefold()
    elif isinstance(actual, str):
        found = _normal(actual)
        same = said == found or (len(said) >= _MIN_TEXT_CHARS and said in found)
    else:
        same = False
    return ("VERIFIED", "") if same else ("MISMATCH", "the text differs")


def _compare_number(claimed: float, unit: str, field: str, actual: Any) -> tuple[Verdict, str]:
    if isinstance(actual, bool):
        same = claimed == float(actual)
        return ("VERIFIED", "") if same else ("MISMATCH", "the value differs")
    if isinstance(actual, list):
        actual, dimension = len(actual), "number"  # "rollouts: 0"
    else:
        dimension = _dimension_of_field(field)
    if actual is None:
        return "MISMATCH", "the tool returned no value"
    if not isinstance(actual, (int, float)):
        parsed = _number(actual) if isinstance(actual, str) else None
        if parsed is None or parsed[1]:
            return "MISMATCH", "the field holds text"
        actual = parsed[0]

    base = float(actual)
    if dimension == "minutes":
        base, dimension = base * 60_000, "time"
        unit = unit or "min"
    unit = unit.strip().lstrip("_")  # "_ms", copied from the field name
    if unit:
        known = _UNITS.get(unit.casefold())
        if known is None:
            if dimension != "number":
                return "UNVERIFIED", f"unknown unit {unit!r}"
            known = ("number", 1.0)  # a counted thing: "failed pulls"
        if known[0] != dimension:
            return "MISMATCH", f"unit {unit!r} does not fit this field"
        claimed *= known[1]

    if dimension == "number" and isinstance(actual, int):
        same = claimed == base
        return ("VERIFIED", "") if same else ("MISMATCH", "a count must match exactly")
    error = abs(claimed - base) / max(abs(base), 1e-9)
    if error <= TOLERANCE + 1e-9:
        return "VERIFIED", ""
    return "MISMATCH", f"off by {error:.0%}" if base else "the value is 0"


def check_evidence(
    item: EvidenceItem, rank: int, calls: Mapping[str, RecordedCall]
) -> EvidenceCheck:
    def result(verdict: Verdict, reason: str, actual: Any = _MISSING) -> EvidenceCheck:
        shown = None if actual is _MISSING else str(actual)[:200]
        return EvidenceCheck(
            hypothesis_rank=rank,
            tool_call_id=item.tool_call_id,
            metric_or_field=item.metric_or_field,
            claimed=f"{item.claimed_value} {item.unit}".strip(),
            actual=shown,
            verdict=verdict,
            reason=reason,
        )

    call = calls.get(item.tool_call_id)
    if call is None:
        return result("UNVERIFIED", "no such tool call in this investigation")
    if call.status != "ok":
        return result("UNVERIFIED", "the tool call failed")
    found = _candidates(call.payload, item.metric_or_field)
    if not found:
        return result("UNVERIFIED", "no such field in the tool result")

    keys = re.findall(r"[^.\[\]]+", item.metric_or_field)
    field = next((k for k in reversed(keys) if not k.isdigit()), "")
    number = _number(item.claimed_value)
    first: EvidenceCheck | None = None
    for actual in found:
        if number is None or (isinstance(actual, str) and _number(actual) is None):
            verdict, reason = _compare_text(str(item.claimed_value), actual)
        else:
            verdict, reason = _compare_number(number[0], item.unit or number[1], field, actual)
        check = result(verdict, reason, actual)
        if verdict == "VERIFIED":
            return check
        first = first or check
    assert first is not None
    return first


def verify_report(
    report: IncidentReport, calls: Mapping[str, RecordedCall]
) -> tuple[IncidentReport, Verification]:
    """Check all evidence and scale each hypothesis' confidence by its verified share.

    The order of the hypotheses is left as the model gave it.
    """
    checks: list[EvidenceCheck] = []
    warnings: list[str] = []
    hypotheses = []
    for hypothesis in report.hypotheses:
        own = [check_evidence(item, hypothesis.rank, calls) for item in hypothesis.evidence]
        checks += own
        bad = [c for c in own if c.verdict != "VERIFIED"]
        for c in bad:
            actual = "" if c.actual is None else f", recorded {c.actual}"
            warnings.append(
                f"H{c.hypothesis_rank} {c.verdict}: {c.metric_or_field} claimed {c.claimed}"
                f"{actual} ({c.reason})"
            )
        share = 1 - len(bad) / len(own) if own else 0.0
        hypotheses.append(
            hypothesis.model_copy(update={"confidence": round(hypothesis.confidence * share, 3)})
        )
    verified = report.model_copy(update={"hypotheses": hypotheses})
    return verified, Verification(checks=checks, warnings=warnings)
