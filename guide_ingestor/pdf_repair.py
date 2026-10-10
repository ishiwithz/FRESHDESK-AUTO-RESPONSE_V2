"""Put back text lines that pymupdf4llm skips because an inline icon touches them.

The legacy converter drops every text line whose rectangle meets an image rectangle, so a step
such as "Click on [icon] button to save." vanishes and its icon is dumped after the page
footer. `repair_markdown` rebuilds those lines from the page's own text (icon marker at its x
position) and files them after the nearest preceding line the converter did write.
"""

import re
from dataclasses import dataclass
from typing import Any

_BASELINE_TOLERANCE = 2.0  # pt: pieces within this are one visual line
_GAP_TOLERANCE = 10.0  # pt: blank space allowed between pieces of one visual line
_EDGE_TOLERANCE = 6.0  # pt: an icon this close to a line's end still belongs to it
_MAX_ICON_HEIGHT_IN_LINES = 3.0  # an inline icon is at most this many line heights tall
_PRESENT_RATIO = 0.5  # a line is "mostly absent" below this share of its word triples
_MARKDOWN_CHARS = re.compile(r"[*_#|>`]")
_WORD = re.compile(r"[a-z0-9]+")
_BLANK_RUNS = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class Piece:
    """One line of text as the PDF lays it out."""

    x0: float
    y0: float
    x1: float
    y1: float
    baseline: float
    text: str


@dataclass(frozen=True)
class PlacedImage:
    """A raster that has a marker, with its rectangle on the page."""

    marker: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass(frozen=True)
class VisualLine:
    pieces: tuple[Piece, ...]

    @property
    def x0(self) -> float:
        return self.pieces[0].x0

    @property
    def x1(self) -> float:
        return max(p.x1 for p in self.pieces)

    @property
    def y0(self) -> float:
        return min(p.y0 for p in self.pieces)

    @property
    def y1(self) -> float:
        return max(p.y1 for p in self.pieces)


def words(text: str) -> list[str]:
    """Lower-case words with markdown styling characters and punctuation removed."""
    return _WORD.findall(_MARKDOWN_CHARS.sub(" ", text).lower())


def page_pieces(page: Any) -> list[Piece]:
    """Non-blank text lines of `page` in reading order."""
    pieces = []
    for block in page.get_text("dict", sort=True)["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            text = "".join(span["text"] for span in line["spans"]).strip()
            if not text or not line["spans"]:
                continue
            x0, y0, x1, y1 = line["bbox"]
            baseline = float(line["spans"][0]["origin"][1])
            pieces.append(Piece(x0, y0, x1, y1, baseline, text))
    return pieces


def _in_gap(image: PlacedImage, left: Piece, right: Piece) -> bool:
    return image.x0 >= left.x1 - _GAP_TOLERANCE and image.x1 <= right.x0 + _GAP_TOLERANCE


def group_visual_lines(pieces: list[Piece], images: list[PlacedImage]) -> list[VisualLine]:
    """Merge pieces on one baseline, left to right, unless a wide gap separates them."""
    rows: list[list[Piece]] = []
    for piece in sorted(pieces, key=lambda p: (p.baseline, p.x0)):
        if rows and abs(rows[-1][0].baseline - piece.baseline) <= _BASELINE_TOLERANCE:
            rows[-1].append(piece)
        else:
            rows.append([piece])
    lines: list[VisualLine] = []
    for row in rows:
        row.sort(key=lambda p: p.x0)
        current = [row[0]]
        for piece in row[1:]:
            left = current[-1]
            icons = [i for i in images if _in_gap(i, left, piece)]
            allowed = sum(i.x1 - i.x0 for i in icons) + _GAP_TOLERANCE * (len(icons) + 1)
            if piece.x0 - left.x1 <= allowed:
                current.append(piece)
            else:
                lines.append(VisualLine(tuple(current)))
                current = [piece]
        lines.append(VisualLine(tuple(current)))
    return sorted(lines, key=lambda line: (line.pieces[0].baseline, line.x0))


def _touches(line: VisualLine, image: PlacedImage) -> bool:
    height = line.y1 - line.y0
    return (
        image.y0 < line.y1
        and line.y0 < image.y1
        and image.x1 >= line.x0 - _EDGE_TOLERANCE
        and image.x0 <= line.x1 + _EDGE_TOLERANCE
        and image.y1 - image.y0 <= _MAX_ICON_HEIGHT_IN_LINES * height
    )


def _is_mostly_absent(tokens: list[str], md_lines: list[list[str]], md_triples: set[str]) -> bool:
    if not tokens:
        return False
    if len(tokens) < 3:
        return _find_line(tokens, md_lines) is None
    triples = [" ".join(tokens[i : i + 3]) for i in range(len(tokens) - 2)]
    present = sum(1 for t in triples if t in md_triples)
    return present / len(triples) < _PRESENT_RATIO


def _find_line(tokens: list[str], md_lines: list[list[str]]) -> int | None:
    """Index of the first markdown line whose words contain `tokens` as a run."""
    needle = f" {' '.join(tokens)} "
    for index, line in enumerate(md_lines):
        if needle in f" {' '.join(line)} ":
            return index
    return None


def _triples(md_lines: list[list[str]]) -> set[str]:
    return {" ".join(line[i : i + 3]) for line in md_lines for i in range(len(line) - 2)}


def _rebuild(line: VisualLine, icons: list[PlacedImage]) -> str:
    parts = [(p.x0, p.text) for p in line.pieces] + [(i.x0, i.marker) for i in icons]
    text = " ".join(part for _, part in sorted(parts, key=lambda item: item[0]))
    return re.sub(r"[ \t]+", " ", text).strip()


def _anchor(
    lines: list[VisualLine], index: int, rebuilt: set[int], md_lines: list[list[str]]
) -> int:
    """Markdown line index after which line `index` goes; -1 means the top of the page."""
    for before in range(index - 1, -1, -1):
        if before in rebuilt:
            continue
        tokens = words(" ".join(p.text for p in lines[before].pieces))
        if len(tokens) < 2:
            continue
        found = _find_line(tokens, md_lines)
        if found is not None:
            return found
    return -1


def _clear_marker(
    edits: dict[int, str | None], md_lines: list[str], index: int, marker: str, rebuilt: str
) -> None:
    """Take the converter's own copy of `marker` out of the markdown (the rebuilt line has it).

    A line that is only the marker, or only the marker plus text the rebuilt line repeats, is
    dropped; otherwise just the marker is removed from it.
    """
    current = edits.get(index, md_lines[index])
    if current is None:
        return
    rest = words(current.replace(marker, " "))
    repeated = f" {' '.join(rest)} " in f" {' '.join(words(rebuilt))} "
    edits[index] = None if not rest or repeated else current.replace(marker, "").strip()


def repair_markdown(markdown: str, pieces: list[Piece], images: list[PlacedImage]) -> str:
    """`markdown` with the text lines touched by an inline icon put back, markers in place.

    Each repaired icon keeps exactly one marker: the converter's own copy is removed.
    """
    md_lines = markdown.split("\n")
    md_words = [words(line) for line in md_lines]
    md_triples = _triples(md_words)
    where = {i.marker: n for i in images for n, line in enumerate(md_lines) if i.marker in line}
    movable = [i for i in images if i.marker in where]
    lines = group_visual_lines(pieces, images)
    moved: set[str] = set()
    rebuilt: dict[int, str] = {}
    edits: dict[int, str | None] = {}
    for index, line in enumerate(lines):
        icons = [i for i in movable if i.marker not in moved and _touches(line, i)]
        tokens = words(" ".join(p.text for p in line.pieces))
        if not icons or not _is_mostly_absent(tokens, md_words, md_triples):
            continue
        rebuilt[index] = _rebuild(line, icons)
        for icon in icons:
            moved.add(icon.marker)
            _clear_marker(edits, md_lines, where[icon.marker], icon.marker, rebuilt[index])
    if not rebuilt:
        return markdown
    inserts: dict[int, list[str]] = {}
    for index, text in rebuilt.items():
        anchor = _anchor(lines, index, set(rebuilt), md_words)
        inserts.setdefault(anchor, []).append(text)
    out: list[str] = []
    for text in inserts.get(-1, []):
        out.extend([text, ""])
    for number, md_line in enumerate(md_lines):
        current = edits.get(number, md_line)
        if current is not None:
            out.append(current)
        for text in inserts.get(number, []):
            out.extend(["", text, ""])
    return _BLANK_RUNS.sub("\n\n", "\n".join(out)).strip()
