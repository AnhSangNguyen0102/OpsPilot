import math
from typing import Any

import pytest

from opspilot.backends.promql import NAME, Engine, PromqlError, Samples

MIN = 60_000


def _counter(name: str, per_scrape: float, scrapes: int = 41, **labels: str) -> Samples:
    """A counter scraped every 15 s from t=0 (41 scrapes: ten minutes)."""
    return Samples(
        {NAME: name, **labels},
        [i * 15_000 for i in range(scrapes)],
        [1000 + i * per_scrape for i in range(scrapes)],
    )


def _at(series: list[Samples], query: str, at: int = 10 * MIN) -> Any:
    found = Engine(series).query_range(query, at, at, 15_000)
    return {tuple(sorted(labels.items())): points[0][1] for labels, points in found}


def test_rate_and_increase_extrapolate_to_the_window() -> None:
    series = [_counter("reqs", 30)]

    assert _at(series, "rate(reqs[2m])")[()] == pytest.approx(2.0)
    assert _at(series, "increase(reqs[2m])")[()] == pytest.approx(240.0)


def test_a_counter_reset_is_not_a_decrease() -> None:
    values = [100.0, 110.0, 5.0, 15.0]
    series = [Samples({NAME: "c"}, [0, 15_000, 30_000, 45_000], values)]

    # 10 + 5 + 10 within 45 s, extrapolated by the 15 s that are missing from the minute.
    assert _at(series, "increase(c[1m])", 45_000)[()] == pytest.approx(25 * 60 / 45, rel=0.01)


def test_a_series_that_begins_in_the_window_is_not_extrapolated_far() -> None:
    series = [Samples({NAME: "c"}, [540_000, 555_000, 570_000, 585_000, 600_000], [0, 1, 2, 3, 4])]

    assert _at(series, "increase(c[10m])")[()] == pytest.approx(4.0)


def test_histogram_quantile_interpolates() -> None:
    series = [
        _counter("lat_bucket", per, le=le) for le, per in [("0.1", 5), ("0.5", 9), ("+Inf", 10)]
    ]

    result = _at(series, "histogram_quantile(0.9, sum by (le) (rate(lat_bucket[5m])))")

    assert result[()] == pytest.approx(0.5)
    assert _at(series, "histogram_quantile(0.99, rate(lat_bucket[5m]))")[()] == 0.5


def test_aggregation_matchers_and_binary_operators() -> None:
    series = [
        _counter("reqs", 9, service="a", status="200"),
        _counter("reqs", 1, service="a", status="503"),
        _counter("reqs", 4, service="b", status="200"),
    ]
    share = (
        '100 * sum by (service) (increase(reqs{status=~"5.."}[5m]))'
        " / sum by (service) (increase(reqs[5m]))"
    )

    assert _at(series, share) == {(("service", "a"),): pytest.approx(10.0)}
    assert _at(series, 'sum(rate(reqs{service="c"}[5m])) or vector(0)') == {(): 0.0}
    assert _at(series, "count(reqs) by (service) > 1") == {(("service", "a"),): 2.0}
    assert _at(series, "topk(1, rate(reqs[5m]))") == {
        (("service", "a"), ("status", "200")): pytest.approx(0.6)
    }


def test_a_series_that_ended_is_gone_after_a_minute() -> None:
    series = [Samples({NAME: "up"}, [0], [1.0])]

    assert _at(series, "up", 30_000) == {((NAME, "up"),): 1.0}
    assert _at(series, "up", 60_000) == {}


def test_nan_for_a_histogram_without_traffic() -> None:
    series = [_counter("b", 0, le="1"), _counter("b", 0, le="+Inf")]

    assert math.isnan(_at(series, "histogram_quantile(0.9, rate(b[5m]))")[()])


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("sum(", "parse error"),
        ("rate(reqs)", "range vector"),
        ("reqs[5m]", "range vector"),
        ("label_replace(reqs)", "not supported"),
        ("max_over_time(rate(reqs[1m])[5m:1m])", "subqueries"),
        ("reqs / on(service) group_left() reqs", "group_left"),
        ("reqs @ 5", "@ modifier"),
        ('reqs{a=~"("}', "invalid regular expression"),
    ],
)
def test_what_it_cannot_do_is_an_error_not_a_wrong_number(query: str, message: str) -> None:
    with pytest.raises(PromqlError, match=message):
        _at([_counter("reqs", 1)], query)
