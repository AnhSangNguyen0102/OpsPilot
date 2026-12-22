from opspilot.tools.base import ToolContext
from opspilot.tools.runbook_index import RunbookIndex, chunk_markdown
from opspilot.tools.runbooks import RunbookArgs, search_runbooks
from tests.unit.tools.fakes import FakeBackend

OOM = """# Container killed for memory (OOMKilled)

Intro line.

## Symptoms
Pod restarts with exit code 137, reason OOMKilled, memory at the limit.

## Fix
Roll back the release that lowered the memory limit, or restart pods to clear a leak.
"""

REDIS = """# Slow Redis

## Symptoms
Redis latency high, inventory p95 up, cache timeouts in the logs.
"""


def test_chunks_follow_level_two_headings() -> None:
    chunks = chunk_markdown(OOM, "oom")

    assert [(c.doc_title, c.section) for c in chunks] == [
        ("Container killed for memory (OOMKilled)", "Container killed for memory (OOMKilled)"),
        ("Container killed for memory (OOMKilled)", "Symptoms"),
        ("Container killed for memory (OOMKilled)", "Fix"),
    ]


def test_search_ranks_the_matching_section_first() -> None:
    index = RunbookIndex(chunk_markdown(OOM, "oom") + chunk_markdown(REDIS, "redis"))
    ctx = ToolContext(FakeBackend(), runbooks=index)

    result = search_runbooks(ctx, RunbookArgs(query="pod OOMKilled exit code 137", top_k=2))

    top = result["results"][0]
    assert (top["doc_title"], top["section"]) == (
        "Container killed for memory (OOMKilled)",
        "Symptoms",
    )
    assert 0 < top["similarity_score"] <= 1
    assert top["content_snippet"].startswith("Pod restarts with exit code 137")


def test_search_without_runbooks_returns_nothing() -> None:
    ctx = ToolContext(FakeBackend(), runbooks=RunbookIndex([]))

    result = search_runbooks(ctx, RunbookArgs(query="redis latency"))

    assert result["results"] == []
    assert "note" in result
