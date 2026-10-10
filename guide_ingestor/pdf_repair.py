"""Put back text lines that pymupdf4llm skips because an inline icon touches them.

The legacy converter drops every text line whose rectangle meets an image rectangle, so a step
such as "Click on [icon] button to save." vanishes and its icon is dumped elsewhere (often after
the page footer). `repair_markdown` rebuilds those lines from the page's own text (the icon
marker between the words at its x position) and files them where reading order puts them:
after the markdown line of the nearest preceding page line, never inside a markdown table, and
directly before the next line when that line continues the same paragraph.
"""

import math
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
_NON_SPACE = re.compile(r"\S+")


@dataclass(frozen=True)
class Piece:
    """One line of text as the PDF lays it out; `char_x[i]` is the centre x of `text[i]`."""

    x0: float
    y0: float
    x1: float
    y1: float
    baseline: float
    text: str
    char_x: tuple[float, ...]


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
    """Non-blank text lines of `page` in reading order, with each character's centre x."""
    pieces = []
    for block in page.get_text("rawdict", sort=True)["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            chars = [char for span in line["spans"] for char in span["chars"]]
            text = "".join(char["c"] for char in chars)
            if not text.strip():
                continue
            x0, y0, x1, y1 = line["bbox"]
            baseline = float(line["spans"][0]["origin"][1])
            centres = tuple(
                (char["bbox"][0] + char["bbox"][2]) / 2 for char in chars for _ in char["c"]
            )
            pieces.append(Piece(x0, y0, x1, y1, baseline, text, centres))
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


def _line_words(line: VisualLine) -> list[str]:
    return words(" ".join(p.text for p in line.pieces))


def _touches(line: VisualLine, image: PlacedImage) -> bool:
    height = line.y1 - line.y0
    return (
        image.y0 < line.y1
        and line.y0 < image.y1
        and image.x1 >= line.x0 - _EDGE_TOLERANCE
        and image.x0 <= line.x1 + _EDGE_TOLERANCE
        and image.y1 - image.y0 <= _MAX_ICON_HEIGHT_IN_LINES * height
    )


def _occurrences(tokens: list[str], md_text: list[str]) -> list[int]:
    """Indices of the markdown lines whose words contain `tokens` as a run."""
    needle = f" {' '.join(tokens)} "
    return [index for index, line in enumerate(md_text) if needle in line]


def _is_mostly_absent(tokens: list[str], md_text: list[str], md_triples: set[str]) -> bool:
    if not tokens:
        return False
    if len(tokens) < 3:
        return not _occurrences(tokens, md_text)
    triples = [" ".join(tokens[i : i + 3]) for i in range(len(tokens) - 2)]
    present = sum(1 for t in triples if t in md_triples)
    return present / len(triples) < _PRESENT_RATIO


def _triples(md_words: list[list[str]]) -> set[str]:
    return {" ".join(line[i : i + 3]) for line in md_words for i in range(len(line) - 2)}


def _placed_words(piece: Piece) -> list[tuple[float, str]]:
    """The piece's words (split at white space) with the centre x of each."""
    found = []
    for match in _NON_SPACE.finditer(piece.text):
        first, last = piece.char_x[match.start()], piece.char_x[match.end() - 1]
        found.append(((first + last) / 2, match.group()))
    return found


def _rebuild(line: VisualLine, icons: list[PlacedImage]) -> str:
    """The line's text with each icon's marker placed by x, never inside a word.

    An icon inside one piece's extent (in a run of spaces, as in "Click on [icon] Button")
    goes before the first word of that piece whose centre is right of the icon's centre.
    Any other icon goes between the pieces, by its left edge, so a label that an icon only
    partly overlaps stays whole.
    """
    items = [(p.x0, centre, word) for p in line.pieces for centre, word in _placed_words(p)]
    for icon in icons:
        host = next((p for p in line.pieces if p.x0 <= icon.x0 and icon.x1 <= p.x1), None)
        if host is None:
            items.append((icon.x0, -math.inf, icon.marker))
        else:
            items.append((host.x0, (icon.x0 + icon.x1) / 2, icon.marker))
    return " ".join(text for *_, text in sorted(items, key=lambda item: item[:2]))


def _align(candidates: list[list[int]], weights: list[int]) -> list[int | None]:
    """The markdown line of each page line on the reading-order chain that covers most words.

    `candidates[i]` lists the markdown lines holding page line i (`weights[i]` words). Along
    the chain both page and markdown lines strictly increase. Among equally heavy chains the
    later occurrence wins: a line's true copy is the last one before the lines that follow it,
    and earlier copies belong to earlier text (a table header repeated in its rows).
    Lines off the chain get None.
    """
    nodes = [(line, md) for line, found in enumerate(candidates) for md in found]
    best = [(weights[line], -1) for line, _ in nodes]  # (chain weight, predecessor's md line)
    back = [-1] * len(nodes)
    for n, (line, md) in enumerate(nodes):
        for m in range(n):
            prev_line, prev_md = nodes[m]
            key = (best[m][0] + weights[line], prev_md)
            if prev_line < line and prev_md < md and key > best[n]:
                best[n], back[n] = key, m
    chain: list[int | None] = [None] * len(candidates)
    node = max(range(len(nodes)), key=lambda k: (best[k][0], nodes[k][1]), default=-1)
    while node >= 0:
        chain[nodes[node][0]] = nodes[node][1]
        node = back[node]
    return chain


def _same_paragraph(upper: VisualLine, lower: VisualLine) -> bool:
    """`lower` is the next line of `upper`'s paragraph: one column, only line spacing between."""
    return lower.y0 - upper.y1 < upper.y1 - upper.y0 and lower.x0 < upper.x1 and upper.x0 < lower.x1


def _continuation(lines: list[VisualLine], index: int, rebuilt: dict[int, str]) -> int | None:
    """The first kept line that continues the paragraph of rebuilt line `index`, if any."""
    current = index
    while current + 1 < len(lines) and _same_paragraph(lines[current], lines[current + 1]):
        current += 1
        if current not in rebuilt:
            return current
    return None


def _is_table(md_line: str) -> bool:
    return md_line.lstrip().startswith("|")


def _after_table(anchor: int, md_lines: list[str]) -> int:
    """Move an insertion point that falls inside a markdown table to the table's last line."""
    while 0 <= anchor < len(md_lines) - 1 and all(map(_is_table, md_lines[anchor : anchor + 2])):
        anchor += 1
    return anchor


def _anchors(
    lines: list[VisualLine], rebuilt: dict[int, str], md_lines: list[str], md_text: list[str]
) -> dict[int, int]:
    """Markdown line index after which each rebuilt line goes; -1 means the top of the page.

    Default: after the nearest preceding page line on the reading-order chain. When the
    rebuilt line's paragraph continues on a kept line, directly before that line instead.
    """
    tokens = [_line_words(line) for line in lines]  # a line without words (a rule) never anchors
    chain = _align(
        [
            [] if i in rebuilt or not found else _occurrences(found, md_text)
            for i, found in enumerate(tokens)
        ],
        [len(found) for found in tokens],
    )
    anchors: dict[int, int] = {}
    for index in rebuilt:
        anchor = max((md for md in chain[:index] if md is not None), default=-1)
        follower = _continuation(lines, index, rebuilt)
        if follower is not None and (after := chain[follower]) is not None and after > anchor:
            anchor = after - 1
        anchors[index] = _after_table(anchor, md_lines)
    return anchors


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


def _rebuild_lines(
    lines: list[VisualLine], images: list[PlacedImage], md_lines: list[str], md_text: list[str]
) -> tuple[dict[int, str], dict[int, str | None]]:
    """Rebuilt text per skipped page line, and the markdown edits that remove moved markers.

    A skipped line whose icon an earlier line already took (an icon taller than one line) is
    rebuilt as text only, so each icon keeps exactly one marker.
    """
    md_triples = _triples([line.split() for line in md_text])
    where = {i.marker: n for i in images for n, line in enumerate(md_lines) if i.marker in line}
    movable = [i for i in images if i.marker in where]
    moved: set[str] = set()
    rebuilt: dict[int, str] = {}
    edits: dict[int, str | None] = {}
    for index, line in enumerate(lines):
        touching = [i for i in movable if _touches(line, i)]
        if not touching or not _is_mostly_absent(_line_words(line), md_text, md_triples):
            continue
        icons = [i for i in touching if i.marker not in moved]
        rebuilt[index] = _rebuild(line, icons)
        for icon in icons:
            moved.add(icon.marker)
            _clear_marker(edits, md_lines, where[icon.marker], icon.marker, rebuilt[index])
    return rebuilt, edits


def repair_markdown(markdown: str, pieces: list[Piece], images: list[PlacedImage]) -> str:
    """`markdown` with the text lines touched by an inline icon put back, markers in place.

    Each repaired icon keeps exactly one marker: the converter's own copy is removed.
    """
    md_lines = markdown.split("\n")
    md_text = [f" {' '.join(words(line))} " for line in md_lines]
    lines = group_visual_lines(pieces, images)
    rebuilt, edits = _rebuild_lines(lines, images, md_lines, md_text)
    if not rebuilt:
        return markdown
    inserts: dict[int, list[str]] = {}
    for index, anchor in sorted(_anchors(lines, rebuilt, md_lines, md_text).items()):
        inserts.setdefault(anchor, []).append(rebuilt[index])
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
