"""Readable search output (no database)."""

from __future__ import annotations

from uuid import uuid4

from guide_ingestor.present import format_results
from kb_core.search import Hit, SearchResult


def _hit(
    *,
    score: float = 0.0323,
    heading_path: str | None = "PeoplesHR > Absence > 3.3 Application",
    title: str = "Absence guide",
    content: str = "Open the leave form.",
    via: str = "hybrid",
) -> Hit:
    return Hit(
        chunk_id=uuid4(),
        document_id=uuid4(),
        source_id="HRM-HBS-ABS-UGD.pdf",
        title=title,
        heading_path=heading_path,
        chunk_type="section",
        content=content,
        score=score,
        images=(),
        closed_at=None,
        company_id=None,
        via=via,  # type: ignore[arg-type]
    )


def test_ranks_scores_paths_and_vias_per_block() -> None:
    result = SearchResult(
        guides=[
            _hit(score=0.03279, heading_path="A > B", via="error_message"),
            _hit(score=0.5, heading_path=None, title="Fallback title", via="linked"),
        ],
        tickets=[_hit(score=0.016, heading_path="T > U")],
    )

    lines = format_results(result).splitlines()

    assert lines[0] == "GUIDES"
    assert lines[1] == " 1. 0.0328  A > B  [error_message]"
    assert lines[2] == "    Open the leave form."
    assert lines[3] == " 2. 0.5000  Fallback title  [linked]"
    assert "TICKETS" in lines
    assert lines[lines.index("TICKETS") + 1] == " 1. 0.0160  T > U  [hybrid]"


def test_content_is_whitespace_collapsed_and_cut_to_200_characters() -> None:
    content = "word\n\n  " + "x" * 300
    out = format_results(SearchResult([_hit(content=content)], [])).splitlines()

    assert out[2] == "    " + ("word " + "x" * 300)[:200]
    assert len(out[2]) == 4 + 200


def test_whitespace_is_collapsed_before_the_cut() -> None:
    content = "a" + "\n\t " * 300 + "b"  # collapses to "a b"
    out = format_results(SearchResult([_hit(content=content)], [])).splitlines()

    assert out[2] == "    a b"


def test_empty_blocks_show_none() -> None:
    assert format_results(SearchResult([], [])).splitlines() == [
        "GUIDES",
        "(none)",
        "",
        "TICKETS",
        "(none)",
    ]


def test_blocks_are_separated_by_a_blank_line() -> None:
    out = format_results(SearchResult([_hit()], [_hit()])).splitlines()

    assert out.index("TICKETS") - 1 == out.index("") and out.count("") == 1
