import re
from pathlib import Path

import pymupdf
import pytest

from guide_ingestor.pdf_parse import ParsedDocument, PyMuPdf4LlmParser

GUIDE = (
    Path(__file__).resolve().parents[2] / "data/user-guides/Absence Management/HBS-HRM-ABS-UGD.pdf"
)

pytestmark = [
    pytest.mark.realguides,
    pytest.mark.skipif(not GUIDE.is_file(), reason="real Absence guide not present"),
]


@pytest.fixture(scope="module")
def parsed() -> ParsedDocument:
    return PyMuPdf4LlmParser().parse(GUIDE.read_bytes(), GUIDE.name)


@pytest.fixture(scope="module")
def plain_text() -> list[str]:
    """PyMuPDF plain text per page, read independently of the parser."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pymupdf, "_get_layout", None)
        return [page.get_text("text") for page in pymupdf.open(GUIDE)]


@pytest.fixture(scope="module")
def raster_counts() -> list[int]:
    """Embedded raster instances with a non-empty bbox, per page (independent of the parser)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pymupdf, "_get_layout", None)  # page loads are far slower with it on
        doc = pymupdf.open(GUIDE)
        return [
            sum(1 for info in page.get_image_info() if not pymupdf.Rect(info["bbox"]).is_empty)
            for page in doc
        ]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]{3,}", text.lower())


def _table_rows(markdown: str) -> list[str]:
    return [line for line in markdown.splitlines() if line.startswith("|")]


def test_absence_guide_has_148_pages(parsed: ParsedDocument) -> None:
    assert [p.number for p in parsed.pages] == list(range(1, 149))


def test_every_raster_instance_has_one_marker(
    parsed: ParsedDocument, raster_counts: list[int]
) -> None:
    mismatches = {
        p.number: (p.markdown.count("[[IMG:"), len(p.images), raster_counts[p.number - 1])
        for p in parsed.pages
        if not p.markdown.count("[[IMG:") == len(p.images) == raster_counts[p.number - 1]
    }
    assert mismatches == {}, "page: (markers, images, raster instances)"


def test_no_raster_is_left_unplaced(parsed: ParsedDocument) -> None:
    assert parsed.unplaced_images == 0


def test_page_34_images_have_native_sizes(parsed: ParsedDocument) -> None:
    page = parsed.pages[33]
    assert page.markdown.count("[[IMG:34:") == 3
    assert sorted((i.width, i.height) for i in page.images) == [(118, 27), (296, 35), (447, 327)]


def test_error_messages_appendix_keeps_its_tables(parsed: ParsedDocument) -> None:
    assert "Error and Information Messages" in parsed.pages[142].markdown
    assert _table_rows(parsed.pages[142].markdown)
    assert _table_rows(parsed.pages[143].markdown)


def test_no_image_links_or_picture_text_left(parsed: ParsedDocument) -> None:
    for page in parsed.pages:
        assert "![](" not in page.markdown
        assert "picture text" not in page.markdown


def test_text_coverage_is_at_least_99_5_percent(
    parsed: ParsedDocument, plain_text: list[str]
) -> None:
    total = missing = 0
    for page, text in zip(parsed.pages, plain_text, strict=True):
        present = set(_words(page.markdown))
        page_words = _words(text)
        total += len(page_words)
        missing += sum(1 for word in page_words if word not in present)
    assert missing / total <= 0.005, f"{missing} of {total} words missing"


def test_inline_icon_steps_are_rebuilt_on_page_83(parsed: ParsedDocument) -> None:
    markdown = parsed.pages[82].markdown
    assert re.search(r"Click on \[\[IMG:83:\d+\]\] button to submit", markdown)
    assert re.search(r"Click on the \[\[IMG:83:\d+\]\] button against", markdown)


def test_text_in_diagrams_is_kept_on_page_35(parsed: ParsedDocument, plain_text: list[str]) -> None:
    step = next(line for line in plain_text[34].splitlines() if line.startswith("III."))
    markdown = " ".join(parsed.pages[34].markdown.lower().split())
    words = re.findall(r"[a-z]{4,}", step.lower())
    assert len(words) >= 5
    assert all(word in markdown for word in words)
