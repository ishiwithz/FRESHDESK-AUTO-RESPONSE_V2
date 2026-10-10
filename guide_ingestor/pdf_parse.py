"""Turn a guide PDF into per-page markdown, plain text and screenshots.

Everything after this module (page cleaning, sections, images, chunks) consumes only
`ParsedDocument`, so another parser (e.g. Docling) can replace `PyMuPdf4LlmParser`.

Decision 50: the legacy pymupdf4llm converter (`table_strategy="lines"`) is used, with the layout
analyser switched off and drawings never turned into picture regions (`is_significant` replaced)
while it runs. The layout path boxed only about a third of the screenshots and lost table
structure (the Page | Message appendix), and picture regions swallow the text inside diagrams and
callouts. Markers exist for embedded raster images only, and each carries the native image
bytes and pixel size. pymupdf4llm is pinned by uv.lock; an upgrade must re-check these hooks.
"""

import logging
import re
import struct
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pymupdf
import pymupdf4llm
from pymupdf4llm.helpers import pymupdf_rag

from guide_ingestor.pdf_repair import PlacedImage, page_pieces, repair_markdown

# `pymupdf` is only partly typed; this keeps strict mypy quiet without per-call ignores.
_mu: Any = pymupdf

log = logging.getLogger(__name__)

_IMAGE_LINK = re.compile(r"!\[\]\(([^)\n]*)\)")
_PICTURE_TEXT = re.compile(r"<!-- Start of picture text -->.*?<!-- End of picture text -->", re.S)
_BLANK_RUNS = re.compile(r"\n{3,}")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_RENDER_DPI = 150
_FILE_STEM = "guide"  # pymupdf4llm names written images `<stem>-<page>-<n>.png`
_MARKER = re.compile(r"\[\[IMG:\d+:(\d+)\]\]")
_MIN_PLACED_PX = 16  # smaller images are decorative (decision 44) and not reported as unplaced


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
    # Embedded raster instances (at least 16 px wide and high) that got no marker: the converter
    # drops images nested in a larger one, all but the 30 largest, and near-full-page ones
    # before writing them.
    unplaced_images: int = 0


class PdfParser(Protocol):
    def parse(self, data: bytes, name: str) -> ParsedDocument: ...


@dataclass(frozen=True)
class _Raster:
    """One embedded raster image instance on a page."""

    bbox: tuple[float, float, float, float]
    xref: int  # 0 for inline images
    width: int  # native pixels
    height: int


def clean_markdown(markdown: str) -> str:
    """Remove pymupdf4llm picture-text blocks and the blank-line runs they leave."""
    without_blocks = _PICTURE_TEXT.sub("", markdown)
    return _BLANK_RUNS.sub("\n\n", without_blocks).strip()


def _png_size(png: bytes) -> tuple[int, int]:
    if not png.startswith(_PNG_SIGNATURE) or len(png) < 24:
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", png[16:24])
    return int(width), int(height)


def require_converter_hooks(name: str) -> None:
    """Fail loudly when the installed pymupdf4llm no longer has the function we replace."""
    if not callable(getattr(pymupdf_rag, "is_significant", None)):
        raise PdfParseError(
            f"{name}: pymupdf4llm {pymupdf4llm.__version__} has no pymupdf_rag.is_significant; "
            "the converter hooks in guide_ingestor/pdf_parse.py must be re-checked"
        )


@contextmanager
def _converter_tuned() -> Iterator[None]:
    """Run the legacy converter the way the guides need it, restoring everything on exit.

    - pymupdf's layout analyser (switched on by importing pymupdf4llm) is off: the legacy
      converter finds tables differently, and about eight times faster, without it.
    - `is_significant` says no: vector drawings never become picture regions, so the text
      inside diagrams and callouts stays text (table detection does not use it).
    The settings are process-global; parsing is not thread-safe.
    """
    saved_layout = _mu._get_layout
    saved_significant = pymupdf_rag.is_significant
    _mu._get_layout = None
    pymupdf_rag.is_significant = lambda *args, **kwargs: False
    try:
        yield
    finally:
        _mu._get_layout = saved_layout
        pymupdf_rag.is_significant = saved_significant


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
            found.append(
                _Raster(
                    bbox=tuple(bbox),
                    xref=int(info.get("xref", 0)),
                    width=int(info["width"]),
                    height=int(info["height"]),
                )
            )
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
        self._placed: list[PlacedImage] = []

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
        """Raster instances (at least 16 px wide and high) that no written image matched."""
        return sum(
            1
            for index, r in enumerate(self._rasters)
            if index not in self._used and min(r.width, r.height) >= _MIN_PLACED_PX
        )

    @property
    def placed(self) -> list[PlacedImage]:
        return self._placed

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
        self._placed.append(PlacedImage(marker, *self._rasters[index].bbox))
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


def _renumber(
    markdown: str, images: tuple[PageImage, ...], number: int
) -> tuple[str, tuple[PageImage, ...]]:
    """Number markers in the order they appear in the markdown (repairs can move them)."""
    order = [int(m.group(1)) for m in _MARKER.finditer(markdown)]
    by_old = {int(m.group(1)): img for img in images if (m := _MARKER.fullmatch(img.marker))}
    if sorted(order) != list(range(1, len(images) + 1)) or len(by_old) != len(images):
        return markdown, images
    new = {old: position for position, old in enumerate(order, start=1)}
    renumbered = _MARKER.sub(lambda m: f"[[IMG:{number}:{new[int(m.group(1))]}]]", markdown)
    ordered = tuple(replace(by_old[old], marker=f"[[IMG:{number}:{new[old]}]]") for old in order)
    return renumbered, ordered


class PyMuPdf4LlmParser:
    """`PdfParser` on pymupdf4llm: one markdown string per page, screenshots as PNG bytes."""

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        require_converter_hooks(name)
        doc = _open(data, name)
        page_count = doc.page_count
        native: dict[int, bytes | None] = {}
        try:
            with _converter_tuned(), tempfile.TemporaryDirectory(prefix="guide-images-") as tmp:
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
        if matcher.placed:  # only lines next to a marked image are repaired
            markdown = repair_markdown(markdown, page_pieces(page), matcher.placed)
        markdown, images = _renumber(markdown, images, number)
        parsed = ParsedPage(
            number=number, markdown=markdown, text=page.get_text("text"), images=images
        )
        return parsed, matcher.unplaced
