import re
from pathlib import Path

import pymupdf
import pytest

from guide_ingestor.pdf_parse import PdfParseError, PyMuPdf4LlmParser, clean_markdown


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height))
    pix.set_rect(pix.irect, rgb)
    return bytes(pix.tobytes("png"))


def _synthetic_pdf() -> bytes:
    doc = pymupdf.open()
    page1 = doc.new_page()
    page1.insert_text((72, 100), "1 Overview", fontname="hebo", fontsize=24)
    page1.insert_textbox(
        pymupdf.Rect(72, 130, 520, 260),
        "This synthetic paragraph explains how the overview works. " * 3,
        fontname="helv",
        fontsize=11,
    )
    page2 = doc.new_page()
    page2.insert_textbox(
        pymupdf.Rect(72, 72, 520, 200),
        "Open the screen and press the button to continue. " * 3,
        fontname="helv",
        fontsize=11,
    )
    page2.insert_image(pymupdf.Rect(72, 220, 472, 420), stream=_png(400, 200, (200, 30, 30)))
    page2.insert_textbox(
        pymupdf.Rect(72, 440, 520, 500),
        "Then choose the icon shown next to this sentence.",
        fontname="helv",
        fontsize=11,
    )
    page2.insert_image(pymupdf.Rect(72, 520, 92, 540), stream=_png(20, 20, (30, 30, 200)))
    return bytes(doc.tobytes())


@pytest.fixture(scope="module")
def synthetic_pdf() -> bytes:
    return _synthetic_pdf()


def _png_size(png: bytes) -> tuple[int, int]:
    pix = pymupdf.Pixmap(png)
    return pix.width, pix.height


def test_parse_returns_pages_markdown_and_markers(synthetic_pdf: bytes) -> None:
    doc = PyMuPdf4LlmParser().parse(synthetic_pdf, "synthetic.pdf")

    assert [p.number for p in doc.pages] == [1, 2]
    page1, page2 = doc.pages
    assert "Overview" in page1.markdown
    assert "Overview" in page1.text
    assert page1.images == ()
    assert "synthetic paragraph" in page1.text

    markers = re.findall(r"\[\[IMG:2:(\d+)\]\]", page2.markdown)
    assert markers == ["1", "2"]
    assert [img.marker for img in page2.images] == ["[[IMG:2:1]]", "[[IMG:2:2]]"]
    assert page2.markdown.index("[[IMG:2:1]]") < page2.markdown.index("[[IMG:2:2]]")
    big, small = page2.images
    assert big.width > small.width
    assert big.height > small.height
    for img in page2.images:
        assert img.png.startswith(b"\x89PNG")
        assert _png_size(img.png) == (img.width, img.height)
    assert all("![](" not in p.markdown for p in doc.pages)


def test_picture_text_blocks_removed() -> None:
    raw = (
        "Before\n\n[[IMG:3:1]]\n\n"
        "<!-- Start of picture text -->\nLabel one<br>Label two<br><!-- End of picture text -->\n\n"
        "After the picture\n\n"
        "<!-- Start of picture text -->\n||\n|---|\n|a|\n\n<!-- End of picture text -->\n\nEnd"
    )
    cleaned = clean_markdown(raw)

    assert "picture text" not in cleaned
    assert "Label" not in cleaned
    assert "[[IMG:3:1]]" in cleaned
    assert cleaned.startswith("Before") and cleaned.endswith("End")
    assert "\n\n\n" not in cleaned


@pytest.mark.parametrize("data", [b"not a pdf", b""])
def test_corrupt_pdf_raises(data: bytes) -> None:
    with pytest.raises(PdfParseError, match=r"broken\.pdf"):
        PyMuPdf4LlmParser().parse(data, "broken.pdf")


def test_encrypted_pdf_raises() -> None:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "secret words")
    encrypted = bytes(
        doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    )

    with pytest.raises(PdfParseError, match=r"locked\.pdf") as excinfo:
        PyMuPdf4LlmParser().parse(encrypted, "locked.pdf")
    assert "secret" not in str(excinfo.value)


def test_pdf_without_pages_raises() -> None:
    no_pages = (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\n"
        b"trailer<</Root 1 0 R/Size 3>>\n%%EOF\n"
    )
    with pytest.raises(PdfParseError, match=r"empty\.pdf"):
        PyMuPdf4LlmParser().parse(no_pages, "empty.pdf")


def test_temp_image_directory_removed(
    synthetic_pdf: bytes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    PyMuPdf4LlmParser().parse(synthetic_pdf, "synthetic.pdf")
    assert list(tmp_path.iterdir()) == []
