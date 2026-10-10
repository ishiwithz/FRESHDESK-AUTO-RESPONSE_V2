"""Readable text output for search results (spec section 8)."""

from __future__ import annotations

from kb_core.search import Hit, SearchResult

SNIPPET_CHARS = 200


def _snippet(content: str) -> str:
    return " ".join(content.split())[:SNIPPET_CHARS]


def _hit_lines(rank: int, hit: Hit) -> list[str]:
    label = hit.heading_path or hit.title
    return [f"{rank:>2}. {hit.score:.4f}  {label}  [{hit.via}]", f"    {_snippet(hit.content)}"]


def _block(name: str, hits: list[Hit]) -> list[str]:
    if not hits:
        return [name, "(none)"]
    lines = [name]
    for rank, hit in enumerate(hits, start=1):
        lines.extend(_hit_lines(rank, hit))
    return lines


def format_results(result: SearchResult) -> str:
    """Two blocks, GUIDES then TICKETS: one line per hit plus a 200-character snippet."""
    lines = [*_block("GUIDES", result.guides), "", *_block("TICKETS", result.tickets)]
    return "\n".join(lines)
