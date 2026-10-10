"""Turn a guide PDF into per-page markdown, plain text and screenshots.

Everything after this module (page cleaning, sections, images, chunks) consumes only
`ParsedDocument`, so another parser (e.g. Docling) can replace `PyMuPdf4LlmParser`.
"""

import re
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import pymupdf
import pymupdf4llm

_IMAGE_LINK = re.compile(r"!\[\]\(([^)\n]*)\)")
_PICTURE_TEXT = re.compile(r"<!-- Start of picture text -->.*?<!-- End of picture text -->", re.S)
_BLANK_RUNS = re.compile(r"\n{3,}")
# pymupdf4llm names each written image `<document name>-<page>-<layout box index>.png`.
_IMAGE_FILE = re.compile(r"-(\d+)-(\d+)\.png$")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PdfParseError(ValueError):
    """The PDF cannot be parsed; the message names the guide, never its content."""


@dataclass(frozen=True)
class PageImage:
    marker: str
    png: bytes
    width: int
    height: int


@dataclass(frozen=True)
class ParsedPage:
    number: int
    markdown: str
    text: str
    images: tuple[PageImage, ...]


@dataclass(frozen=True)
class ParsedDocument:
    pages: tuple[ParsedPage, ...]


class PdfParser(Protocol):
    def parse(self, data: bytes, name: str) -> ParsedDocument: ...


def clean_markdown(markdown: str) -> str:
    """Remove pymupdf4llm picture-text blocks and the blank-line runs they leave."""
    without_blocks = _PICTURE_TEXT.sub("", markdown)
    return _BLANK_RUNS.sub("\n\n", without_blocks).strip()


def _png_size(png: bytes) -> tuple[int, int]:
    if not png.startswith(_PNG_SIGNATURE) or len(png) < 24:
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", png[16:24])
    return int(width), int(height)


def _open(data: bytes, name: str) -> Any:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
    except Exception as exc:
        raise PdfParseError(f"{name}: not a readable PDF") from exc
    if doc.needs_pass:
        raise PdfParseError(f"{name}: the PDF is password protected")
    if doc.page_count == 0:
        raise PdfParseError(f"{name}: the PDF has no pages")
    return doc


def _overlaps(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _is_raster_backed(page: Any, bbox: tuple[int, int, int, int]) -> bool:
    """True when an embedded raster image lies under `bbox` (vector drawings have none)."""
    return any(_overlaps(tuple(info["bbox"]), bbox) for info in page.get_image_info())


def _page_boxes(chunk: dict[str, Any]) -> dict[int, tuple[int, int, int, int]]:
    return {int(b["index"]): tuple(b["bbox"]) for b in chunk["page_boxes"]}


def _convert_page(
    chunk: dict[str, Any], page: Any, image_dir: Path, number: int
) -> tuple[str, tuple[PageImage, ...]]:
    boxes = _page_boxes(chunk)
    images: list[PageImage] = []

    def replace(match: re.Match[str]) -> str:
        file_name = match.group(1).replace("\\", "/").rsplit("/", 1)[-1]
        found = _IMAGE_FILE.search(file_name)
        if found is None or not (image_dir / file_name).is_file():
            return ""
        bbox = boxes.get(int(found.group(2)))
        # Flowcharts drawn as shapes are vector graphics: ignored for now (spec §4.5).
        if bbox is not None and not _is_raster_backed(page, bbox):
            return ""
        png = (image_dir / file_name).read_bytes()
        width, height = _png_size(png)
        marker = f"[[IMG:{number}:{len(images) + 1}]]"
        images.append(PageImage(marker=marker, png=png, width=width, height=height))
        return marker

    markdown = _IMAGE_LINK.sub(replace, chunk["text"])
    return clean_markdown(markdown), tuple(images)


class PyMuPdf4LlmParser:
    """`PdfParser` on pymupdf4llm: one markdown string per page, screenshots as PNG bytes."""

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        doc = _open(data, name)
        page_count = doc.page_count
        try:
            with tempfile.TemporaryDirectory(prefix="guide-images-") as tmp:
                chunks = pymupdf4llm.to_markdown(
                    doc,
                    page_chunks=True,
                    write_images=True,
                    image_path=tmp,
                    image_format="png",
                    image_size_limit=0,
                    show_progress=False,
                )
                pages = tuple(
                    self._page(doc, chunk, Path(tmp), index)
                    for index, chunk in enumerate(chunks, start=1)
                )
        except Exception as exc:
            raise PdfParseError(f"{name}: the PDF could not be converted") from exc
        finally:
            doc.close()
        if len(pages) != page_count:
            raise PdfParseError(f"{name}: the PDF could not be converted")
        return ParsedDocument(pages=pages)

    @staticmethod
    def _page(doc: Any, chunk: dict[str, Any], image_dir: Path, index: int) -> ParsedPage:
        number = int(chunk["metadata"].get("page_number", index))
        page = doc[number - 1]
        markdown, images = _convert_page(chunk, page, image_dir, number)
        return ParsedPage(
            number=number, markdown=markdown, text=page.get_text("text"), images=images
        )
