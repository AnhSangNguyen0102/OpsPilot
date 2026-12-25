"""search_runbooks: the runbook sections that match a question (index in runbook_index)."""

from pydantic import Field

from opspilot.tools.base import JsonObject, Tool, ToolArgs, ToolContext

SNIPPET_CHARS = 400


class RunbookArgs(ToolArgs):
    query: str = Field(min_length=2, max_length=300, description="What to look up.")
    top_k: int = Field(default=3, ge=1, le=5, description="Most sections to return.")


def search_runbooks(ctx: ToolContext, args: RunbookArgs) -> JsonObject:
    hits = ctx.runbooks.search(args.query, args.top_k)
    result: JsonObject = {
        "query": args.query,
        "results": [
            {
                "doc_title": chunk.doc_title,
                "section": chunk.section,
                "similarity_score": round(score, 3),
                "content_snippet": chunk.text[:SNIPPET_CHARS],
            }
            for chunk, score in hits
        ],
    }
    if not hits:
        result["note"] = "no runbook section matches the query"
    return result


TOOLS = [
    Tool(
        name="search_runbooks",
        description="Runbook sections that best match a question, with a similarity score.",
        args=RunbookArgs,
        run=search_runbooks,
    )
]
