from pathlib import Path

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


def test_absence_guide_has_148_pages(parsed: ParsedDocument) -> None:
    assert [p.number for p in parsed.pages] == list(range(1, 149))


def test_page_34_has_screenshot_markers(parsed: ParsedDocument) -> None:
    page = parsed.pages[33]
    assert page.markdown.count("[[IMG:34:") >= 3
    assert len(page.images) >= 3


def test_error_messages_appendix_page(parsed: ParsedDocument) -> None:
    assert "Error and Information Messages" in parsed.pages[142].markdown


def test_no_image_links_or_picture_text_left(parsed: ParsedDocument) -> None:
    for page in parsed.pages:
        assert "![](" not in page.markdown
        assert "picture text" not in page.markdown
        assert page.markdown.count("[[IMG:") == len(page.images)
