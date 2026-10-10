"""Turn a guide PDF into per-page markdown, plain text and screenshots.

Everything after this module (page cleaning, sections, images, chunks) consumes only
`ParsedDocument`, so another parser (e.g. Docling) can replace `PyMuPdf4LlmParser`.

Decision 50: the legacy pymupdf4llm converter (`table_strategy="lines"`) is used, with the layout
analyser switched off while it runs. The layout path boxed only about a third of the screenshots
and lost table structure (the Page | Message appendix). Markers exist for embedded raster
images only, and each carries the native image bytes and pixel size.
"""

import logging
import re
import struct
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pymupdf
from pymupdf4llm.helpers import pymupdf_rag

# `pymupdf` is only partly typed; this keeps strict mypy quiet without per-call ignores.
_mu: Any = pymupdf

log = logging.getLogger(__name__)

_IMAGE_LINK = re.compile(r"!\[\]\(([^)\n]*)\)")
_PICTURE_TEXT = re.compile(r"<!-- Start of picture text -->.*?<!-- End of picture text -->", re.S)
_BLANK_RUNS = re.compile(r"\n{3,}")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RENDER_DPI = 150
_FILE_STEM = "guide"  # pymupdf4llm names written images `<stem>-<page>-<n>.png`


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
    # Embedded raster instances that got no marker: the converter drops images nested in a
    # larger one, tiny ones, all but the 30 largest, and near-full-page ones before writing them.
    unplaced_images: int = 0


class PdfParser(Protocol):
    def parse(self, data: bytes, name: str) -> ParsedDocument: ...


@dataclass(frozen=True)
class _Raster:
    """One embedded raster image instance on a page."""

    bbox: tuple[float, float, float, float]
    xref: int  # 0 for inline images


def clean_markdown(markdown: str) -> str:
    """Remove pymupdf4llm picture-text blocks and the blank-line runs they leave."""
    without_blocks = _PICTURE_TEXT.sub("", markdown)
    return _BLANK_RUNS.sub("\n\n", without_blocks).strip()


def _png_size(png: bytes) -> tuple[int, int]:
    if not png.startswith(_PNG_SIGNATURE) or len(png) < 24:
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", png[16:24])
    return int(width), int(height)


@contextmanager
def _layout_analyser_off() -> Iterator[None]:
    """Run without pymupdf's layout analyser, which pymupdf4llm switches on at import.

    The legacy converter finds tables differently (and about eight times faster) without it.
    The setting is process-global, so it is restored on exit; parsing is not thread-safe.
    """
    saved = _mu._get_layout
    _mu._get_layout = None
    try:
        yield
    finally:
        _mu._get_layout = saved


def _open(data: bytes, name: str) -> Any:
    try:
        doc = _mu.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfParseError(f"{name}: not a readable PDF") from exc
    if doc.needs_pass:
        raise PdfParseError(f"{name}: the PDF is password protected")
    if doc.page_count == 0:
        raise PdfParseError(f"{name}: the PDF has no pages")
    return doc


def _rasters(page: Any) -> list[_Raster]:
    found = []
    for info in page.get_image_info(xrefs=True):
        bbox = _mu.Rect(info["bbox"])
        if not bbox.is_empty:
            found.append(_Raster(bbox=tuple(bbox), xref=int(info.get("xref", 0))))
    return found


def _crop(page: Any, raster: _Raster) -> Any:
    """The same render pymupdf4llm writes for this rectangle."""
    return page.get_pixmap(clip=_mu.Rect(raster.bbox), dpi=_RENDER_DPI)


def _same_pixels(a: Any, b: Any) -> bool:
    return (a.width, a.height) == (b.width, b.height) and bytes(a.samples) == bytes(b.samples)


def _to_rgb_png(pix: Any) -> bytes:
    """RGB PNG of `pix`; gray and CMYK are converted, transparency is flattened onto white."""
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = _mu.Pixmap(_mu.csRGB, pix)
    if pix.alpha:
        rgba = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 4)
        alpha = rgba[:, :, 3:4].astype(np.uint16)
        flat = (rgba[:, :, :3] * alpha + 255 * (255 - alpha) + 127) // 255
        pix = _mu.Pixmap(_mu.csRGB, pix.width, pix.height, flat.astype(np.uint8).tobytes(), False)
    return bytes(pix.tobytes("png"))


def _native_png(doc: Any, xref: int) -> bytes | None:
    """The embedded image itself (not a render of its page area) as an RGB PNG."""
    if xref <= 0:
        return None
    try:
        pix = _mu.Pixmap(doc, xref)
        smask = int(doc.extract_image(xref).get("smask", 0))
        if smask and not pix.alpha:
            pix = _mu.Pixmap(pix, _mu.Pixmap(doc, smask))  # the soft mask becomes alpha
        return _to_rgb_png(pix)
    except Exception:  # mupdf raises its own error types; the render fallback is always valid
        return None


class _PageImages:
    """Matches the images pymupdf4llm wrote for one page to the page's embedded rasters.

    pymupdf4llm names a written file after its position in a list that also holds vector
    clusters, and does not expose that list. A file belongs to a raster when it is
    pixel-identical to the render of the raster's rectangle (same call, same dpi); anything
    else is a vector cluster or a full-page render and gets no marker.
    """

    def __init__(self, doc: Any, page: Any, image_dir: Path, native: dict[int, bytes | None]):
        self._doc = doc
        self._page = page
        self._dir = image_dir
        self._native = native
        self._rasters = _rasters(page)
        self._crops: dict[int, Any] = {}
        self._used: set[int] = set()

    def _match(self, written: Any) -> int | None:
        for index, raster in enumerate(self._rasters):
            if index in self._used:
                continue
            crop = self._crops.setdefault(index, _crop(self._page, raster))
            if _same_pixels(crop, written):
                return index
        return None

    @property
    def unplaced(self) -> int:
        """Raster instances on the page that no written image matched."""
        return len(self._rasters) - len(self._used)

    def _native_for(self, xref: int) -> bytes | None:
        if xref not in self._native:
            self._native[xref] = _native_png(self._doc, xref)
        return self._native[xref]

    def image_for(self, file_name: str, marker: str) -> PageImage | None:
        path = self._dir / file_name
        if not path.is_file():
            return None
        index = self._match(_mu.Pixmap(str(path)))
        if index is None:
            return None
        self._used.add(index)
        # Inline images (xref 0) and undecodable ones fall back to the 150 dpi crop that
        # pymupdf4llm wrote.
        png = self._native_for(self._rasters[index].xref) or path.read_bytes()
        width, height = _png_size(png)
        return PageImage(marker=marker, png=png, width=width, height=height)


def _convert_page(
    markdown: str, number: int, images: _PageImages
) -> tuple[str, tuple[PageImage, ...]]:
    found: list[PageImage] = []

    def replace(match: re.Match[str]) -> str:
        file_name = match.group(1).replace("\\", "/").rsplit("/", 1)[-1]
        image = images.image_for(file_name, f"[[IMG:{number}:{len(found) + 1}]]")
        if image is None:
            return ""
        found.append(image)
        return image.marker

    return clean_markdown(_IMAGE_LINK.sub(replace, markdown)), tuple(found)


class PyMuPdf4LlmParser:
    """`PdfParser` on pymupdf4llm: one markdown string per page, screenshots as PNG bytes."""

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        doc = _open(data, name)
        page_count = doc.page_count
        native: dict[int, bytes | None] = {}
        try:
            with _layout_analyser_off(), tempfile.TemporaryDirectory(prefix="guide-images-") as tmp:
                chunks = pymupdf_rag.to_markdown(
                    doc,
                    filename=_FILE_STEM,
                    page_chunks=True,
                    write_images=True,
                    image_path=tmp,
                    image_format="png",
                    image_size_limit=0,
                    dpi=_RENDER_DPI,
                    table_strategy="lines",
                    show_progress=False,
                )
                results = [
                    self._page(doc, chunk, Path(tmp), index, native)
                    for index, chunk in enumerate(chunks, start=1)
                ]
        except Exception as exc:
            raise PdfParseError(f"{name}: the PDF could not be converted") from exc
        finally:
            doc.close()
        if len(results) != page_count:
            raise PdfParseError(f"{name}: the PDF could not be converted")
        pages = tuple(page for page, _ in results)
        unplaced = {page.number: count for page, count in results if count}
        if unplaced:
            log.warning(
                "unplaced images",
                extra={"file": name, "count": sum(unplaced.values()), "pages": sorted(unplaced)},
            )
        return ParsedDocument(pages=pages, unplaced_images=sum(unplaced.values()))

    @staticmethod
    def _page(
        doc: Any,
        chunk: dict[str, Any],
        image_dir: Path,
        index: int,
        native: dict[int, bytes | None],
    ) -> tuple[ParsedPage, int]:
        number = int(chunk["metadata"].get("page", index))
        page = doc[number - 1]
        matcher = _PageImages(doc, page, image_dir, native)
        markdown, images = _convert_page(chunk["text"], number, matcher)
        parsed = ParsedPage(
            number=number, markdown=markdown, text=page.get_text("text"), images=images
        )
        return parsed, matcher.unplaced
