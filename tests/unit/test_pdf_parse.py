import logging
import re
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from pymupdf4llm.helpers import pymupdf_rag

from guide_ingestor.pdf_parse import (
    PageImage,
    PdfParseError,
    PyMuPdf4LlmParser,
    _renumber,
    clean_markdown,
)


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height))
    pix.set_rect(pix.irect, rgb)
    return bytes(pix.tobytes("png"))


def _encoded(
    colorspace: Any, size: tuple[int, int], color: tuple[int, ...], alpha: bool, fmt: str = "png"
) -> bytes:
    pix = pymupdf.Pixmap(colorspace, pymupdf.IRect(0, 0, *size), alpha)
    pix.set_rect(pix.irect, color)
    return bytes(pix.tobytes(fmt))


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
    # native pixel sizes, not the (different) sizes the images are drawn at
    assert [(img.width, img.height) for img in page2.images] == [(400, 200), (20, 20)]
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


def test_vector_shapes_get_no_marker() -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(pymupdf.Rect(72, 72, 520, 120), "Intro paragraph.", fontname="helv")
    page.insert_image(pymupdf.Rect(72, 140, 272, 240), stream=_png(200, 100, (10, 120, 10)))
    for i in range(3):  # a flowchart: filled boxes joined by lines
        box = pymupdf.Rect(72 + i * 140, 300, 172 + i * 140, 350)
        page.draw_rect(box, color=(0, 0, 0), fill=(0.8, 0.9, 1))
        page.insert_textbox(box, f"Step {i}", fontname="helv", fontsize=10)
        if i:
            page.draw_line((box.x0 - 40, 325), (box.x0, 325), color=(0, 0, 0))

    parsed = PyMuPdf4LlmParser().parse(bytes(doc.tobytes()), "shapes.pdf")

    (only,) = parsed.pages
    assert only.markdown.count("[[IMG:") == 1
    assert [(i.width, i.height) for i in only.images] == [(200, 100)]
    assert "![](" not in only.markdown


def test_native_images_are_rgb_pngs_at_native_size() -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    shown = [pymupdf.Rect(72, 72 + i * 120, 172, 132 + i * 120) for i in range(3)]
    page.insert_image(shown[0], stream=_encoded(pymupdf.csRGB, (80, 40), (200, 0, 0, 128), True))
    page.insert_image(shown[1], stream=_encoded(pymupdf.csGRAY, (60, 30), (90,), False))
    page.insert_image(
        shown[2], stream=_encoded(pymupdf.csCMYK, (50, 25), (0, 255, 255, 0), False, "jpeg")
    )

    (only,) = PyMuPdf4LlmParser().parse(bytes(doc.tobytes()), "formats.pdf").pages

    assert [(i.width, i.height) for i in only.images] == [(80, 40), (60, 30), (50, 25)]
    for img in only.images:
        pix = pymupdf.Pixmap(img.png)
        assert (pix.width, pix.height, pix.n, pix.alpha) == (img.width, img.height, 3, 0)
    assert [i.marker for i in only.images] == ["[[IMG:1:1]]", "[[IMG:1:2]]", "[[IMG:1:3]]"]
    red = pymupdf.Pixmap(only.images[0].png)
    r, g, b = red.pixel(10, 10)
    assert r > g and b > 100  # half-transparent red is flattened onto white, not onto black


def test_layout_analyser_setting_is_restored(synthetic_pdf: bytes) -> None:
    before = pymupdf._get_layout
    PyMuPdf4LlmParser().parse(synthetic_pdf, "synthetic.pdf")
    assert pymupdf._get_layout is before
    with pytest.raises(PdfParseError):
        PyMuPdf4LlmParser().parse(b"not a pdf", "broken.pdf")
    assert pymupdf._get_layout is before


def test_shape_overlapping_a_raster_adds_no_marker() -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    raster = pymupdf.Rect(72, 140, 272, 240)
    page.insert_image(raster, stream=_png(200, 100, (10, 120, 10)))
    for i in range(3):  # a flowchart whose first box straddles the raster's lower edge
        box = pymupdf.Rect(150 + i * 120, 215, 250 + i * 120, 265)
        page.draw_rect(box, color=(0, 0, 0), fill=(0.8, 0.9, 1))
        page.insert_textbox(box, f"Step {i}", fontname="helv", fontsize=10)
        if i:
            page.draw_line((box.x0 - 20, 240), (box.x0, 240), color=(0, 0, 0))

    (only,) = PyMuPdf4LlmParser().parse(bytes(doc.tobytes()), "overlap.pdf").pages

    assert only.markdown.count("[[IMG:") == 1
    assert [(i.width, i.height) for i in only.images] == [(200, 100)]
    assert "![](" not in only.markdown


def _nested_raster_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(72, 100, 272, 200), stream=_png(200, 100, (10, 120, 10)))
    page.insert_image(pymupdf.Rect(100, 120, 140, 140), stream=_png(40, 20, (200, 10, 10)))
    return bytes(doc.tobytes())


def test_nested_raster_is_counted_as_unplaced(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="guide_ingestor.pdf_parse"):
        parsed = PyMuPdf4LlmParser().parse(_nested_raster_pdf(), "nested.pdf")

    (only,) = parsed.pages
    assert only.markdown.count("[[IMG:") == 1
    assert [(i.width, i.height) for i in only.images] == [(200, 100)]
    assert parsed.unplaced_images == 1
    (record,) = [r for r in caplog.records if r.getMessage() == "unplaced images"]
    assert record.levelno == logging.WARNING
    assert (record.file, record.count, record.pages) == ("nested.pdf", 1, [1])  # type: ignore[attr-defined]


def test_no_warning_when_every_raster_is_placed(
    synthetic_pdf: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="guide_ingestor.pdf_parse"):
        parsed = PyMuPdf4LlmParser().parse(synthetic_pdf, "synthetic.pdf")
    assert parsed.unplaced_images == 0
    assert caplog.records == []


def test_inline_icon_line_is_kept_in_one_line_with_one_marker() -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 100), "1. Open the form from the main menu.", fontname="helv", fontsize=11
    )
    page.insert_text((72, 130), "2. Click on", fontname="helv", fontsize=11)
    page.insert_image(pymupdf.Rect(135, 118, 151, 134), stream=_png(32, 32, (30, 30, 200)))
    page.insert_text((156, 130), "button to save.", fontname="helv", fontsize=11)
    page.insert_text((72, 160), "3. Close the form when finished.", fontname="helv", fontsize=11)

    (only,) = PyMuPdf4LlmParser().parse(bytes(doc.tobytes()), "icon.pdf").pages

    assert only.markdown.count("[[IMG:") == 1
    assert "2. Click on [[IMG:1:1]] button to save." in only.markdown.splitlines()
    assert only.markdown.index("1. Open") < only.markdown.index("[[IMG:1:1]]")
    assert only.markdown.index("[[IMG:1:1]]") < only.markdown.index("3. Close")
    assert [(i.width, i.height) for i in only.images] == [(32, 32)]


def test_text_inside_a_drawn_callout_is_kept() -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), "Intro sentence before the callout.", fontname="helv", fontsize=11)
    for i in range(3):
        box = pymupdf.Rect(72 + i * 150, 150, 202 + i * 150, 200)
        page.draw_rect(box, color=(0, 0, 0), fill=(1, 1, 0.7))
        page.insert_textbox(box, f"Remember step number {i}", fontname="helv", fontsize=10)
        if i:
            page.draw_line((box.x0 - 20, 175), (box.x0, 175), color=(0, 0, 0))

    (only,) = PyMuPdf4LlmParser().parse(bytes(doc.tobytes()), "callout.pdf").pages

    for i in range(3):
        assert f"Remember step number {i}" in only.markdown.replace("\n", " ")
    assert "[[IMG:" not in only.markdown and "![](" not in only.markdown


def test_converter_hook_exists_and_is_restored_after_parsing(synthetic_pdf: bytes) -> None:
    original = pymupdf_rag.is_significant
    PyMuPdf4LlmParser().parse(synthetic_pdf, "synthetic.pdf")
    assert pymupdf_rag.is_significant is original
    with pytest.raises(PdfParseError):
        PyMuPdf4LlmParser().parse(b"not a pdf", "broken.pdf")
    assert pymupdf_rag.is_significant is original


def test_missing_converter_hook_fails_loudly(
    synthetic_pdf: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(pymupdf_rag, "is_significant")
    with pytest.raises(PdfParseError, match=r"is_significant") as excinfo:
        PyMuPdf4LlmParser().parse(synthetic_pdf, "synthetic.pdf")
    assert "pymupdf4llm" in str(excinfo.value)


def _nested_pdf(inner_px: int) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(72, 100, 272, 200), stream=_png(200, 100, (10, 120, 10)))
    page.insert_image(
        pymupdf.Rect(100, 120, 140, 140), stream=_png(inner_px, inner_px, (200, 10, 10))
    )
    return bytes(doc.tobytes())


@pytest.mark.parametrize(("inner_px", "expected"), [(15, 0), (16, 1)])
def test_unplaced_images_ignore_rasters_under_16_px(
    inner_px: int, expected: int, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="guide_ingestor.pdf_parse"):
        parsed = PyMuPdf4LlmParser().parse(_nested_pdf(inner_px), "nested.pdf")

    assert parsed.unplaced_images == expected
    assert len([r for r in caplog.records if r.getMessage() == "unplaced images"]) == expected


def test_markers_are_renumbered_in_order_of_appearance() -> None:
    images = tuple(PageImage(f"[[IMG:4:{n}]]", bytes([n]), 20, 20) for n in (1, 2, 3))
    markdown = "a [[IMG:4:2]]\n\nb [[IMG:4:1]]\n\nc [[IMG:4:3]]"

    fixed, ordered = _renumber(markdown, images, 4)

    assert fixed == "a [[IMG:4:1]]\n\nb [[IMG:4:2]]\n\nc [[IMG:4:3]]"
    assert [(i.marker, i.png) for i in ordered] == [
        ("[[IMG:4:1]]", b"\x02"),
        ("[[IMG:4:2]]", b"\x01"),
        ("[[IMG:4:3]]", b"\x03"),
    ]


def test_both_lines_beside_a_tall_icon_are_kept_with_one_marker() -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 100), "1. Open the form from the main menu.", fontname="helv", fontsize=11
    )
    page.insert_text((72, 130), "2. Click on", fontname="helv", fontsize=11)
    page.insert_image(pymupdf.Rect(135, 118, 157, 140), stream=_png(44, 44, (30, 30, 200)))
    page.insert_text((160, 130), "button to save the record.", fontname="helv", fontsize=11)
    page.insert_text(
        (72, 145), "This keeps the changes you made today.", fontname="helv", fontsize=11
    )
    page.insert_text((72, 175), "3. Close the form when finished.", fontname="helv", fontsize=11)

    (only,) = PyMuPdf4LlmParser().parse(bytes(doc.tobytes()), "tall.pdf").pages

    lines = [line for line in only.markdown.splitlines() if line.strip()]
    assert lines[-4:] == [
        "1. Open the form from the main menu.",
        "2. Click on [[IMG:1:1]] button to save the record.",
        "This keeps the changes you made today.",
        "3. Close the form when finished.",
    ]
    assert only.markdown.count("[[IMG:") == 1


def test_icon_drawn_over_spaces_gets_its_marker_between_the_words() -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 100), "6. Open the form from the main menu.", fontname="helv", fontsize=11
    )
    before = "7. Click on"
    page.insert_text(
        (72, 130), f"{before}          Button to open it.", fontname="helv", fontsize=11
    )
    left = 72 + pymupdf.get_text_length(f"{before}  ", fontname="helv", fontsize=11)
    page.insert_image(pymupdf.Rect(left, 120, left + 14, 134), stream=_png(28, 28, (30, 30, 200)))

    (only,) = PyMuPdf4LlmParser().parse(bytes(doc.tobytes()), "spaces.pdf").pages

    assert "7. Click on [[IMG:1:1]] Button to open it." in only.markdown.splitlines()
    assert only.markdown.count("[[IMG:") == 1
