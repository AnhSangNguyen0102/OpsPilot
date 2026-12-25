import ast
from pathlib import Path

from opspilot.tools.catalog import load_catalog, render_catalog
from opspilot.tools.registry import ALL_TOOLS, REGISTRY, declarations

PACKAGE = Path(__file__).parents[3] / "opspilot"
PLANNED = {
    "get_service_golden_signals",
    "get_pod_resources",
    "get_dependency_metrics",
    "search_error_logs",
    "get_k8s_events",
    "get_recent_deploys",
    "search_runbooks",
}


def test_the_seven_planned_tools_are_registered() -> None:
    assert set(REGISTRY) == PLANNED
    assert len(ALL_TOOLS) == len(PLANNED)


def test_every_agent_tool_is_read_only() -> None:
    assert all(tool.read_only for tool in ALL_TOOLS)


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_tools_and_agent_never_import_the_executor() -> None:
    """Plan section 3.5: only opspilot/executor may change the cluster."""
    for package in ("tools", "agent", "backends"):
        for path in (PACKAGE / package).rglob("*.py"):
            offending = {n for n in _imports(path) if n.startswith("opspilot.executor")}
            assert not offending, f"{path} imports {offending}"


def test_declarations_carry_a_json_schema() -> None:
    by_name = {d["name"]: d for d in declarations()}

    golden = by_name["get_service_golden_signals"]
    assert golden["description"]
    assert golden["parameters"]["required"] == ["service"]
    assert golden["parameters"]["properties"]["window_min"]["maximum"] == 180
    assert golden["parameters"]["additionalProperties"] is False
    assert "title" not in golden["parameters"]


def test_catalog_dependencies_are_described() -> None:
    catalog = load_catalog()

    for name, service in catalog.services.items():
        missing = set(service.dependencies) - set(catalog.dependencies)
        assert not missing, f"{name}: {missing}"


def test_rendered_catalog_names_every_service_and_target() -> None:
    text = render_catalog()

    assert "Namespace: shoplite" in text
    assert "- inventory: " in text
    assert "Dependencies: postgres, redis." in text
    assert "- payment-provider: " in text
