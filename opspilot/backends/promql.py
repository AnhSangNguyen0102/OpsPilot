"""PromQL over recorded samples, for replay without a Prometheus server (ADR 0004).

Covers what the tools use and what a model is likely to write in the free-form ablation:
selectors, `offset`, rate/increase/..._over_time, histogram_quantile, aggregations with
by/without, arithmetic, comparisons and set operators with on/ignoring. Anything else
(subqueries, group_left, label_replace...) raises PromqlError, which the model sees as a
tool error. tests/integration/test_snapshot_live.py compares the results with Prometheus.
"""

import math
import operator
import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

Labels = dict[str, str]
NAME = "__name__"
# Prometheus looks back 5 minutes for the latest sample unless a staleness marker ends the
# series earlier (pod deleted, target gone). The API does not return the markers, so a series
# counts as ended when three scrapes (15 s each) are missing.
LOOKBACK_MS = 50_000


class PromqlError(ValueError):
    """Syntax error, or a feature this evaluator does not have."""


@dataclass(frozen=True)
class Samples:
    """One series: millisecond timestamps, ascending, and their values."""

    labels: Labels  # with __name__
    ts: Sequence[int]
    values: Sequence[float]


@dataclass(frozen=True)
class Point:
    labels: Labels
    value: float


Vector = list[Point]
Value = float | Vector


# --- syntax tree ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Number:
    value: float


@dataclass(frozen=True)
class Matcher:
    label: str
    op: str
    value: str

    def matches(self, labels: Labels) -> bool:
        actual = labels.get(self.label, "")
        if self.op == "=":
            return actual == self.value
        if self.op == "!=":
            return actual != self.value
        found = re.fullmatch(self.value, actual) is not None
        return found if self.op == "=~" else not found


@dataclass(frozen=True)
class Selector:
    matchers: tuple[Matcher, ...]
    range_ms: int | None = None
    offset_ms: int = 0


@dataclass(frozen=True)
class Call:
    name: str
    args: tuple["Node", ...]


@dataclass(frozen=True)
class Aggregate:
    op: str
    arg: "Node"
    labels: tuple[str, ...] = ()
    without: bool = False
    param: float | None = None


@dataclass(frozen=True)
class Binary:
    op: str
    left: "Node"
    right: "Node"
    on: tuple[str, ...] | None = None
    ignoring: tuple[str, ...] = ()
    as_bool: bool = False


Node = Number | Selector | Call | Aggregate | Binary

# --- parser ---------------------------------------------------------------------------------

_TOKEN = re.compile(
    r"""\s*(?:
      (?P<duration>(?:\d+(?:ms|[smhdwy]))+)(?![\w.])
    | (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)
    | (?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`)
    | (?P<name>[a-zA-Z_:][\w:]*)
    | (?P<op>=~|!~|!=|==|>=|<=|[-+*/%^<>=(){}\[\],:@])
    )""",
    re.VERBOSE,
)
_UNIT_MS = {
    "ms": 1,
    "s": 1000,
    "m": 60_000,
    "h": 3_600_000,
    "d": 86_400_000,
    "w": 604_800_000,
    "y": 31_536_000_000,
}
_AGGREGATIONS = {"sum", "avg", "max", "min", "count", "topk", "bottomk"}
_PRECEDENCE = [
    {"or"},
    {"and", "unless"},
    {"==", "!=", ">", "<", ">=", "<="},
    {"+", "-"},
    {"*", "/", "%"},
]
_SET_OPS = {"or", "and", "unless"}


def _duration_ms(text: str) -> int:
    return sum(int(n) * _UNIT_MS[u] for n, u in re.findall(r"(\d+)(ms|[smhdwy])", text))


def _unquote(text: str) -> str:
    if text[0] == "`":
        return text[1:-1]
    escapes = {"n": "\n", "t": "\t", "r": "\r"}
    return re.sub(r"\\(.)", lambda m: escapes.get(m[1], m[1]), text[1:-1])


class _Parser:
    def __init__(self, text: str) -> None:
        self._tokens: list[tuple[str, str]] = []
        pos = 0
        text = text.rstrip()
        while pos < len(text):
            match = _TOKEN.match(text, pos)
            if match is None or match.lastgroup is None:
                raise PromqlError(f"parse error at {text[pos : pos + 20]!r}")
            self._tokens.append((match.lastgroup, match[match.lastgroup]))
            pos = match.end()
        self._i = 0

    def _peek(self) -> tuple[str, str]:
        return self._tokens[self._i] if self._i < len(self._tokens) else ("end", "end of query")

    def _next(self) -> tuple[str, str]:
        token = self._peek()
        self._i += 1
        return token

    def _accept(self, text: str) -> bool:
        if self._peek()[1] == text and self._peek()[0] != "string":
            self._i += 1
            return True
        return False

    def _expect(self, text: str) -> None:
        if not self._accept(text):
            raise PromqlError(f"parse error: expected {text!r}, found {self._peek()[1]!r}")

    def _take(self, kind: str) -> str:
        found, text = self._next()
        if found != kind:
            raise PromqlError(f"parse error: expected a {kind}, found {text!r}")
        return text

    def parse(self) -> Node:
        node = self._binary(0)
        if self._peek()[0] != "end":
            raise PromqlError(f"parse error: unexpected {self._peek()[1]!r}")
        return node

    def _binary(self, level: int) -> Node:
        if level == len(_PRECEDENCE):
            return self._unary()
        left = self._binary(level + 1)
        while self._peek()[0] in {"op", "name"} and self._peek()[1] in _PRECEDENCE[level]:
            op = self._next()[1]
            as_bool = self._accept("bool")
            on: tuple[str, ...] | None = None
            ignoring: tuple[str, ...] = ()
            if self._accept("on"):
                on = self._label_list()
            elif self._accept("ignoring"):
                ignoring = self._label_list()
            if self._peek()[1] in {"group_left", "group_right"}:
                raise PromqlError(f"{self._peek()[1]} is not supported on snapshots")
            left = Binary(op, left, self._binary(level + 1), on, ignoring, as_bool)
        return left

    def _unary(self) -> Node:
        if self._accept("-"):
            return Binary("*", Number(-1.0), self._unary())
        self._accept("+")
        node = self._modifiers(self._primary())
        if self._peek()[1] == "^":
            raise PromqlError("operator ^ is not supported on snapshots")
        return node

    def _primary(self) -> Node:
        kind, text = self._peek()
        if kind == "number":
            self._next()
            return Number(float(text))
        if self._accept("("):
            node = self._binary(0)
            self._expect(")")
            return node
        if text == "{" and kind == "op":
            return Selector(self._matchers())
        if kind != "name":
            raise PromqlError(f"parse error: unexpected {text!r}")
        self._next()
        following = self._peek()[1]
        if text in _AGGREGATIONS and following in {"(", "by", "without"}:
            return self._aggregate(text)
        if following == "(":
            return self._call(text)
        named = Matcher(NAME, "=", text)
        return Selector((named, *(self._matchers() if following == "{" else ())))

    def _modifiers(self, node: Node) -> Node:
        if self._accept("["):
            if not isinstance(node, Selector):
                raise PromqlError("subqueries are not supported on snapshots")
            range_ms = _duration_ms(self._take("duration"))
            if self._peek()[1].startswith(":"):  # ":1m" is read as one name
                raise PromqlError("subqueries are not supported on snapshots")
            self._expect("]")
            node = Selector(node.matchers, range_ms)
        if self._accept("offset"):
            if not isinstance(node, Selector):
                raise PromqlError("offset must follow a selector")
            node = Selector(node.matchers, node.range_ms, _duration_ms(self._take("duration")))
        if self._peek()[1] == "@":
            raise PromqlError("the @ modifier is not supported on snapshots")
        return node

    def _matchers(self) -> tuple[Matcher, ...]:
        self._expect("{")
        found = []
        while not self._accept("}"):
            label = self._take("name")
            op = self._next()[1]
            if op not in {"=", "!=", "=~", "!~"}:
                raise PromqlError(f"parse error: {op!r} is not a label matcher")
            value = _unquote(self._take("string"))
            if op in {"=~", "!~"}:
                try:
                    re.compile(value)
                except re.error as exc:
                    raise PromqlError(f"invalid regular expression {value!r}: {exc}") from exc
            found.append(Matcher(label, op, value))
            if not self._accept(","):
                self._expect("}")
                break
        return tuple(found)

    def _label_list(self) -> tuple[str, ...]:
        self._expect("(")
        labels = []
        while not self._accept(")"):
            labels.append(self._take("name"))
            if not self._accept(","):
                self._expect(")")
                break
        return tuple(labels)

    def _arguments(self) -> tuple[Node, ...]:
        self._expect("(")
        args = []
        while not self._accept(")"):
            args.append(self._binary(0))
            if not self._accept(","):
                self._expect(")")
                break
        return tuple(args)

    def _grouping(self) -> tuple[tuple[str, ...], bool] | None:
        for word in ("by", "without"):
            if self._accept(word):
                return self._label_list(), word == "without"
        return None

    def _aggregate(self, op: str) -> Node:
        grouping = self._grouping()
        args = self._arguments()
        labels, without = grouping or self._grouping() or ((), False)
        param = None
        if op in {"topk", "bottomk"}:
            if len(args) != 2 or not isinstance(args[0], Number):
                raise PromqlError(f"{op} needs a number and a vector")
            param, args = args[0].value, args[1:]
        if len(args) != 1:
            raise PromqlError(f"{op} takes one vector")
        return Aggregate(op, args[0], labels, without, param)

    def _call(self, name: str) -> Node:
        if name not in _RANGE_FUNCTIONS and name not in _FUNCTIONS:
            raise PromqlError(f"function {name} is not supported on snapshots")
        args = self._arguments()
        expected = 1 if name in _RANGE_FUNCTIONS else _FUNCTIONS[name]
        if len(args) != expected:
            raise PromqlError(f"{name} takes {expected} argument(s)")
        if name in _RANGE_FUNCTIONS and not (isinstance(args[0], Selector) and args[0].range_ms):
            raise PromqlError(f"{name} needs a range vector such as metric[5m]")
        return Call(name, args)


def parse(text: str) -> Node:
    return _Parser(text).parse()


# --- functions ------------------------------------------------------------------------------

_Range = Callable[[Sequence[int], Sequence[float], int, int], float | None]


def _increase(ts: Sequence[int], values: Sequence[float], start: int, end: int) -> float | None:
    """Prometheus' extrapolatedRate for counters, without the division by the range."""
    if len(ts) < 2:
        return None
    gained = values[-1] - values[0]
    for before, after in pairwise(values):
        if after < before:  # counter reset
            gained += before
    sampled = (ts[-1] - ts[0]) / 1000
    interval = sampled / (len(ts) - 1)
    to_start, to_end = (ts[0] - start) / 1000, (end - ts[-1]) / 1000
    # Extrapolate to the edges of the range, but only half an interval if the series
    # evidently begins or ends inside it, and never below a counter value of zero.
    if to_start >= interval * 1.1:
        to_start = interval / 2
    if gained > 0 and values[0] >= 0:
        to_start = min(to_start, sampled * values[0] / gained)
    if to_end >= interval * 1.1:
        to_end = interval / 2
    return gained * (sampled + to_start + to_end) / sampled


def _rate(ts: Sequence[int], values: Sequence[float], start: int, end: int) -> float | None:
    gained = _increase(ts, values, start, end)
    return None if gained is None else gained / ((end - start) / 1000)


def _irate(ts: Sequence[int], values: Sequence[float], start: int, end: int) -> float | None:
    if len(ts) < 2:
        return None
    gained = values[-1] - values[-2] if values[-1] >= values[-2] else values[-1]
    return gained / ((ts[-1] - ts[-2]) / 1000)


def _over_time(reduce: Callable[[Sequence[float]], float]) -> _Range:
    return lambda ts, values, start, end: reduce(values) if values else None


_RANGE_FUNCTIONS: dict[str, _Range] = {
    "increase": _increase,
    "rate": _rate,
    "irate": _irate,
    "max_over_time": _over_time(max),
    "min_over_time": _over_time(min),
    "sum_over_time": _over_time(math.fsum),
    "avg_over_time": _over_time(lambda v: math.fsum(v) / len(v)),
    "count_over_time": _over_time(lambda v: float(len(v))),
    "last_over_time": _over_time(lambda v: v[-1]),
}
# Other functions and their number of arguments.
_FUNCTIONS = {
    "histogram_quantile": 2,
    "vector": 1,
    "scalar": 1,
    "abs": 1,
    "ceil": 1,
    "floor": 1,
    "round": 1,
    "clamp_min": 2,
    "clamp_max": 2,
}
_SIMPLE: dict[str, Callable[[float], float]] = {
    "abs": abs,
    "ceil": lambda v: float(math.ceil(v)),
    "floor": lambda v: float(math.floor(v)),
    "round": lambda v: float(math.floor(v + 0.5)),
}


def _bucket_quantile(q: float, buckets: list[tuple[float, float]]) -> float:
    """Prometheus' bucketQuantile over (upper bound, cumulative count)."""
    buckets.sort()
    if len(buckets) < 2 or not math.isinf(buckets[-1][0]):
        return math.nan
    counts: list[float] = []
    for _, count in buckets:
        counts.append(max(count, counts[-1]) if counts else count)
    if counts[-1] == 0 or math.isnan(q):
        return math.nan
    if not 0 <= q <= 1:
        return math.inf if q > 1 else -math.inf
    rank = q * counts[-1]
    i = next((i for i, c in enumerate(counts[:-1]) if c >= rank), len(counts) - 1)
    if i == len(counts) - 1:
        return buckets[-2][0]
    upper = buckets[i][0]
    if i == 0 and upper <= 0:
        return upper
    lower, below = (0.0, 0.0) if i == 0 else (buckets[i - 1][0], counts[i - 1])
    inside = counts[i] - below
    return lower + (upper - lower) * ((rank - below) / inside) if inside else upper


def _divide(a: float, b: float) -> float:
    if b == 0:
        return math.nan if a == 0 or math.isnan(a) else math.copysign(math.inf, a)
    return a / b


_ARITHMETIC: dict[str, Callable[[float, float], float]] = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": _divide,
    "%": lambda a, b: math.fmod(a, b) if b else math.nan,
}
_COMPARE: dict[str, Callable[[float, float], bool]] = {
    "==": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    "<": operator.lt,
    ">=": operator.ge,
    "<=": operator.le,
}

# --- evaluation -----------------------------------------------------------------------------

_Key = tuple[tuple[str, str], ...]


def _key(labels: Labels) -> _Key:
    return tuple(sorted(labels.items()))


def _unnamed(labels: Labels) -> Labels:
    return {k: v for k, v in labels.items() if k != NAME}


@dataclass
class Engine:
    """Evaluates queries over a fixed set of series."""

    series: Sequence[Samples]
    _selected: dict[tuple[Matcher, ...], list[Samples]] = field(default_factory=dict)

    def query_range(
        self, text: str, start_ms: int, end_ms: int, step_ms: int
    ) -> list[tuple[Labels, list[tuple[int, float]]]]:
        node = parse(text)
        if isinstance(node, Selector) and node.range_ms:
            raise PromqlError("a range vector cannot be the result; wrap it in rate(...)")
        if step_ms <= 0:
            raise PromqlError("step must be positive")
        found: dict[_Key, tuple[Labels, list[tuple[int, float]]]] = {}
        for at in range(start_ms, end_ms + 1, step_ms):
            value = self._eval(node, at)
            points = [Point({}, value)] if isinstance(value, float) else value
            for p in points:
                found.setdefault(_key(p.labels), (p.labels, []))[1].append((at, p.value))
        return list(found.values())

    def _select(self, matchers: tuple[Matcher, ...]) -> list[Samples]:
        if matchers not in self._selected:
            self._selected[matchers] = [
                s for s in self.series if all(m.matches(s.labels) for m in matchers)
            ]
        return self._selected[matchers]

    def _eval(self, node: Node, at: int) -> Value:
        if isinstance(node, Number):
            return node.value
        if isinstance(node, Selector):
            if node.range_ms:
                raise PromqlError("a range vector needs a function such as rate(...)")
            return self._instant(node, at - node.offset_ms)
        if isinstance(node, Call):
            return self._call(node, at)
        if isinstance(node, Aggregate):
            return self._aggregate(node, at)
        return self._binary(node, at)

    def _vector(self, node: Node, at: int) -> Vector:
        value = self._eval(node, at)
        if isinstance(value, float):
            raise PromqlError("expected a vector, found a number")
        return value

    def _scalar(self, node: Node, at: int) -> float:
        value = self._eval(node, at)
        if not isinstance(value, float):
            raise PromqlError("expected a number, found a vector")
        return value

    def _instant(self, node: Selector, at: int) -> Vector:
        points = []
        for s in self._select(node.matchers):
            i = bisect_right(s.ts, at) - 1
            if i >= 0 and s.ts[i] > at - LOOKBACK_MS:
                points.append(Point(s.labels, s.values[i]))
        return points

    def _call(self, node: Call, at: int) -> Value:
        if node.name in _RANGE_FUNCTIONS:
            selector = node.args[0]
            assert isinstance(selector, Selector) and selector.range_ms
            end = at - selector.offset_ms
            start = end - selector.range_ms
            points = []
            for s in self._select(selector.matchers):
                lo, hi = bisect_right(s.ts, start), bisect_right(s.ts, end)
                value = _RANGE_FUNCTIONS[node.name](s.ts[lo:hi], s.values[lo:hi], start, end)
                if value is not None:
                    points.append(Point(_unnamed(s.labels), value))
            return points
        if node.name == "vector":
            return [Point({}, self._scalar(node.args[0], at))]
        if node.name == "scalar":
            only = self._vector(node.args[0], at)
            return only[0].value if len(only) == 1 else math.nan
        if node.name == "histogram_quantile":
            q = self._scalar(node.args[0], at)
            groups: dict[_Key, list[tuple[float, float]]] = {}
            for p in self._vector(node.args[1], at):
                if "le" in p.labels:
                    rest = {k: v for k, v in _unnamed(p.labels).items() if k != "le"}
                    groups.setdefault(_key(rest), []).append((float(p.labels["le"]), p.value))
            return [Point(dict(k), _bucket_quantile(q, b)) for k, b in groups.items()]
        points = self._vector(node.args[0], at)
        if node.name in _SIMPLE:
            simple = _SIMPLE[node.name]
        else:
            bound = self._scalar(node.args[1], at)
            pick: Callable[[float, float], float] = max if node.name == "clamp_min" else min

            def simple(v: float) -> float:
                return pick(v, bound)

        return [
            Point(_unnamed(p.labels), simple(p.value) if math.isfinite(p.value) else p.value)
            for p in points
        ]

    def _aggregate(self, node: Aggregate, at: int) -> Vector:
        groups: dict[_Key, list[Point]] = {}
        for p in self._vector(node.arg, at):
            if node.without:
                kept = {k: v for k, v in _unnamed(p.labels).items() if k not in node.labels}
            else:
                kept = {k: p.labels[k] for k in node.labels if k in p.labels}
            groups.setdefault(_key(kept), []).append(p)
        if node.param is not None:
            result: Vector = []
            for members in groups.values():
                members.sort(key=lambda p: p.value, reverse=node.op == "topk")
                result += members[: max(int(node.param), 0)]
            return result
        reduce: dict[str, Callable[[list[float]], float]] = {
            "sum": math.fsum,
            "avg": lambda v: math.fsum(v) / len(v),
            "max": max,
            "min": min,
            "count": lambda v: float(len(v)),
        }
        return [
            Point(dict(k), reduce[node.op]([p.value for p in members]))
            for k, members in groups.items()
        ]

    def _binary(self, node: Binary, at: int) -> Value:
        left, right = self._eval(node.left, at), self._eval(node.right, at)
        if node.op in _SET_OPS:
            if isinstance(left, float) or isinstance(right, float):
                raise PromqlError(f"{node.op} works on vectors only")
            return self._set_operation(node, left, right)

        def apply(a: float, b: float) -> float | None:
            if node.op in _ARITHMETIC:
                return _ARITHMETIC[node.op](a, b)
            true = _COMPARE[node.op](a, b)
            if node.as_bool:
                return float(true)
            return a if true else None

        keeps_name = node.op in _COMPARE and not node.as_bool

        def labels_of(p: Point) -> Labels:
            return p.labels if keeps_name else _unnamed(p.labels)

        if isinstance(left, float) and isinstance(right, float):
            if keeps_name:
                raise PromqlError("comparing two numbers needs the bool modifier")
            result = apply(left, right)
            assert result is not None
            return result
        if isinstance(right, float):
            assert not isinstance(left, float)
            pairs = [(p, apply(p.value, right)) for p in left]
            return [Point(labels_of(p), v) for p, v in pairs if v is not None]
        if isinstance(left, float):
            found = []
            for p in right:
                v = apply(left, p.value)
                if v is not None:
                    found.append(Point(labels_of(p), p.value if keeps_name else v))
            return found

        by_key: dict[_Key, Point] = {}
        for p in right:
            if by_key.setdefault(self._match_key(node, p), p) is not p:
                raise PromqlError("many-to-many matching: aggregate first or use on(...)")
        points: Vector = []
        used: set[_Key] = set()
        for p in left:
            key = self._match_key(node, p)
            other = by_key.get(key)
            if other is None:
                continue
            if key in used:
                raise PromqlError("many-to-one matching: aggregate first or use on(...)")
            used.add(key)
            v = apply(p.value, other.value)
            if v is not None:
                labels = labels_of(p)
                if node.on is not None:
                    labels = {k: val for k, val in labels.items() if k in node.on}
                points.append(Point({k: x for k, x in labels.items() if k not in node.ignoring}, v))
        return points

    @staticmethod
    def _match_key(node: Binary, p: Point) -> _Key:
        labels = _unnamed(p.labels)
        if node.on is not None:
            return _key({k: v for k, v in labels.items() if k in node.on})
        return _key({k: v for k, v in labels.items() if k not in node.ignoring})

    def _set_operation(self, node: Binary, left: Vector, right: Vector) -> Vector:
        if node.op == "or":
            present = {self._match_key(node, p) for p in left}
            return [*left, *(p for p in right if self._match_key(node, p) not in present)]
        present = {self._match_key(node, p) for p in right}
        wanted = node.op == "and"
        return [p for p in left if (self._match_key(node, p) in present) is wanted]
