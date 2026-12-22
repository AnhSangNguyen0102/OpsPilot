"""search_error_logs: error lines of a service from Loki, grouped into patterns.

Raw lines would flood the model's context: 200 identical "POST /orders -> 500" lines say
no more than one pattern with count 200. Numbers, ids and addresses inside messages are
masked so that lines differing only by them fall into the same pattern.
"""

import json
import re
from collections import Counter
from datetime import timedelta
from typing import Any

from pydantic import Field

from opspilot.backends.base import LogLine
from opspilot.tools.base import JsonObject, Tool, ToolArgs, ToolContext

# Lines read from Loki per call; patterns are counted over these.
MAX_LINES = 1000
MAX_PATTERN_CHARS = 300

_MASKS = [
    (
        re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
        "<uuid>",
    ),
    (re.compile(r"\b[0-9a-f]{16,}\b", re.I), "<hex>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "<ip>"),
    (re.compile(r"\b\d+(?:\.\d+)?\b"), "<n>"),
]


def mask(text: str) -> str:
    for pattern, placeholder in _MASKS:
        text = pattern.sub(placeholder, text)
    return text


def _exception_summary(exc: Any) -> str | None:
    """`exception` of a structlog line: a list of dicts (dict_tracebacks) or plain text."""
    if isinstance(exc, list) and exc and isinstance(exc[0], dict):
        first = exc[0]
        return f"{first.get('exc_type', 'Exception')}: {first.get('exc_value', '')}"
    if isinstance(exc, str) and exc.strip():
        return exc.strip().splitlines()[-1]
    return None


def pattern_of(record: dict[str, Any]) -> str:
    """One-line summary of a parsed log record, ids and numbers masked."""
    event = str(record.get("event") or record.get("message") or record.get("msg") or "")
    if event == "request" and "route" in record:
        # The access line of a failed request: the route and status are the pattern.
        text = f"{record.get('method', '')} {record['route']} -> {record.get('status', '')}"
        return text.strip()
    parts = [event]
    for key in ("target", "path", "status"):
        if key in record:
            parts.append(f"{key}={record[key]}")
    detail = _exception_summary(record.get("exception")) or record.get("error")
    if detail:
        parts.append(f"error={detail}")
    return mask(" ".join(p for p in parts if p))[:MAX_PATTERN_CHARS]


def _record(line: LogLine) -> dict[str, Any]:
    try:
        parsed = json.loads(line.line)
    except ValueError:
        return {"event": line.line}
    return parsed if isinstance(parsed, dict) else {"event": line.line}


class ErrorLogArgs(ToolArgs):
    service: str = Field(description="ShopLite service, from the catalog.")
    keyword: str = Field(
        default="", max_length=100, description="Optional text the line must contain (any case)."
    )
    window_min: int = Field(default=15, ge=1, le=180, description="Minutes before now.")
    limit: int = Field(default=30, ge=1, le=50, description="Most patterns to return.")


def logql(namespace: str, service: str, keyword: str) -> str:
    query = f'{{namespace="{namespace}", app="{service}"}}'
    if keyword:
        # Backquoted LogQL strings take no escapes; drop the one character they cannot hold.
        query += f" |~ `(?i){re.escape(keyword.replace('`', ''))}`"
    return query + ' | json | level=~"error|critical"'


def search_error_logs(ctx: ToolContext, args: ErrorLogArgs) -> JsonObject:
    ctx.check_service(args.service)
    end = ctx.now()
    start = end - timedelta(minutes=args.window_min)
    lines = ctx.backend.query_logs(
        logql(ctx.catalog.namespaces[0], args.service, args.keyword), start, end, MAX_LINES
    )

    counts: Counter[str] = Counter()
    latest: dict[str, tuple[LogLine, dict[str, Any]]] = {}
    for line in lines:  # newest first: the first line of a pattern is its latest
        record = _record(line)
        pattern = pattern_of(record)
        counts[pattern] += 1
        latest.setdefault(pattern, (line, record))

    patterns = []
    for pattern, count in counts.most_common(args.limit):
        line, record = latest[pattern]
        patterns.append(
            {
                "pattern": pattern,
                "count": count,
                "last_ts": line.ts.isoformat(),
                "pod": line.labels.get("pod"),
                # Lets a person follow one failing request across services.
                "request_id": record.get("request_id"),
            }
        )
    result: JsonObject = {
        "service": args.service,
        "keyword": args.keyword,
        "window_min": args.window_min,
        "error_lines": len(lines),
        "lines_capped": len(lines) >= MAX_LINES,
        "distinct_patterns": len(counts),
        "patterns": patterns,
    }
    if not lines:
        result["note"] = "no error lines for this service in the window"
    return result


TOOLS = [
    Tool(
        name="search_error_logs",
        description=(
            "Error-level log lines of a service over the last window_min minutes, grouped into "
            "patterns with counts, newest sample first. Optional keyword filter."
        ),
        args=ErrorLogArgs,
        run=search_error_logs,
    )
]
