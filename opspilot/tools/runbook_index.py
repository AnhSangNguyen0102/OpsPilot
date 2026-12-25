"""Runbook sections, and a keyword index over them.

docs/runbooks/*.md is chunked by `##` heading. The TF-IDF index here needs no database and
no API key: it serves tests and setups without embeddings. The embedding search is in
runbook_store.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

RUNBOOK_DIR = Path(__file__).parents[2] / "docs" / "runbooks"
_TOKEN = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if len(t) > 1]


@dataclass(frozen=True)
class Chunk:
    doc_title: str
    section: str
    text: str


def chunk_markdown(markdown: str, fallback_title: str) -> list[Chunk]:
    """Split on `## ` headings; the `# ` heading is the document title."""
    title = fallback_title
    section = ""
    body: list[str] = []
    chunks: list[Chunk] = []

    def flush() -> None:
        text = "\n".join(body).strip()
        if text:
            chunks.append(Chunk(title, section or title, text))

    for line in markdown.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## "):
            flush()
            section, body = line[3:].strip(), []
        else:
            body.append(line)
    flush()
    return chunks


def load_chunks(directory: Path) -> list[Chunk]:
    chunks = []
    for path in sorted(directory.glob("*.md")):
        if path.name.lower() != "readme.md":
            chunks += chunk_markdown(path.read_text(encoding="utf-8"), path.stem)
    return chunks


class RunbookSearch(Protocol):
    def search(self, query: str, top_k: int) -> list[tuple[Chunk, float]]:
        """Best sections first, with a similarity of at most 1."""
        ...


class RunbookIndex:
    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        docs = [Counter(tokens(f"{c.doc_title} {c.section} {c.text}")) for c in chunks]
        df: Counter[str] = Counter(t for doc in docs for t in doc)
        n = len(docs)
        self._idf = {t: math.log((1 + n) / (1 + count)) + 1 for t, count in df.items()}
        self._vectors = [self._weigh(doc) for doc in docs]

    @classmethod
    def from_dir(cls, directory: Path) -> "RunbookIndex":
        return cls(load_chunks(directory))

    def _weigh(self, counts: Counter[str]) -> dict[str, float]:
        vector = {t: c * self._idf.get(t, 0.0) for t, c in counts.items()}
        norm = math.sqrt(sum(v * v for v in vector.values())) or 1.0
        return {t: v / norm for t, v in vector.items()}

    def search(self, query: str, top_k: int) -> list[tuple[Chunk, float]]:
        q = self._weigh(Counter(tokens(query)))
        scored = [
            (chunk, sum(w * vec.get(t, 0.0) for t, w in q.items()))
            for chunk, vec in zip(self.chunks, self._vectors, strict=True)
        ]
        scored = [(c, s) for c, s in scored if s > 0]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]


@lru_cache(maxsize=1)
def default_index() -> RunbookIndex:
    return RunbookIndex.from_dir(RUNBOOK_DIR)
