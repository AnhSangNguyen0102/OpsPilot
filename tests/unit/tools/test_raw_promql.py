import pytest

from opspilot.agent.prompts import system_prompt
from opspilot.agent.toolsets import PARAMETERISED, RAW_PROMQL
from opspilot.backends.base import BackendError
from opspilot.tools.base import ToolContext
from opspilot.tools.catalog import load_catalog
from opspilot.tools.raw_promql import RawPromqlArgs, query_promql_raw
from opspilot.tools.registry import REGISTRY
from tests.unit.tools.fakes import FakeBackend, series


def test_a_series_is_summarised() -> None:
    found = series(1.0, 4.0, 0.123456, labels={"__name__": "up", "service": "orders"})
    ctx = ToolContext(FakeBackend(metrics=[(("up",), found)]))

    result = query_promql_raw(ctx, RawPromqlArgs(promql="up"))

    assert result["series"] == [
        {"metric": {"service": "orders"}, "last": 0.1235, "min": 0.1235, "max": 4.0, "avg": 1.71}
    ]
    assert "note" not in result


def test_no_data_is_not_silent() -> None:
    result = query_promql_raw(ToolContext(FakeBackend()), RawPromqlArgs(promql="nope"))

    assert (result["series_total"], result["note"]) == (0, "the query returned no data")


def test_a_bad_query_reaches_the_model_as_an_error() -> None:
    ctx = ToolContext(FakeBackend(error=BackendError("400: parse error")))

    with pytest.raises(BackendError, match="parse error"):
        query_promql_raw(ctx, RawPromqlArgs(promql="sum("))


def test_the_ablation_swaps_only_the_metric_tools() -> None:
    ours, raw = ({t.name for t in s.tools} for s in (PARAMETERISED, RAW_PROMQL))

    assert ours == set(REGISTRY)
    assert raw - ours == {"query_promql_raw"}
    assert ours - raw == {
        "get_service_golden_signals",
        "get_pod_resources",
        "get_dependency_metrics",
    }
    assert all(t.read_only for t in RAW_PROMQL.tools)


def test_the_prompt_names_only_tools_of_its_set() -> None:
    catalog = load_catalog()

    assert "Querying metrics" in system_prompt(catalog, 12, RAW_PROMQL)
    assert "pool_exhausted_count" not in system_prompt(catalog, 12, RAW_PROMQL)
    assert "Querying metrics" not in system_prompt(catalog, 12)
