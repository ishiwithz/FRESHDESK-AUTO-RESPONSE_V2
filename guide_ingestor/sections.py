"""Sections, heading paths and token-aware splitting of a guide's body (spec §4.3, §4.4).

`build_sections` turns the cleaned body pages into numbered sections with their heading path.
Headings are confirmed by the printed contents (`heading_match`, decision 48); with no contents
list at all every `#` heading starts a section (decision 43). Heading-only sections are dropped
but stay in their descendants' paths (decision 41). `split_section` cuts a section over the token
limit at numbered steps or bold sub-headings, then paragraphs, then sentences (decision 42).
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache

import tiktoken

from guide_ingestor.outline import TocEntry, heading_match
from kb_core.text import normalise_heading_text

HEADING_ONLY_TOKENS = 25  # decision 41: a smaller own body means a heading-only section
_ROOT = "PeoplesHR"

_LEADING_HASHES = re.compile(r"^#+\s*")
_SECTION_LINE = re.compile(r"^(?P<number>\d+(?:\.\d+)*)\s+(?P<title>\S.*)$")  # no dot after
_BOLD_RUNS = re.compile(r"(?:\*\*[^*]+\*\*\s*)+")  # a line made only of bold runs
_MAX_TITLE_WORDS = 12
_MARKER = re.compile(r"\[\[IMG:\d+:\d+\]\]")
_HASHES = re.compile(r"^(#{1,6})\s+(?P<title>\S.*)$")
_STEP = re.compile(r"^(?:\d+|[IVXLC]{1,4}|[ivxlc]{1,4})\.\s")
_BOLD_HEADING = re.compile(r"^\*\*[^*]+\*\*\s*$")
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_TABLE_SEPARATOR = re.compile(r"^[\s|:-]+$")
_NOTE_PREFIX = re.compile(r"^[*_\s]*note[*_\s]*:[*_\s]*", re.IGNORECASE)
_LINE_BREAK = re.compile(r"\s*<br\s*/?>\s*", re.IGNORECASE)
_DOCUMENT_LINK = re.compile(r"(?i:refer\s+to\s+(?:the\s+)?document)\s+((?:HBS-HRM|HRM-HBS)-[A-Z]+)")


@cache
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    """Number of `cl100k_base` tokens; special-token look-alikes count as plain text."""
    return len(_encoding().encode(text, disallowed_special=()))


@dataclass(frozen=True)
class Section:
    number: str | None
    title: str
    level: int
    heading_path: str
    body: str  # markdown with image markers
    page_from: int
    page_to: int


@dataclass(frozen=True)
class Piece:
    section: Section
    text: str
    part: int  # 1-based position among the pieces of the section


@dataclass(frozen=True)
class _Heading:
    number: str | None
    title: str
    level: int
    rule: str = ""  # which numbered-heading rule found it: "a", "b" or "c" (decision 51)


@dataclass
class _Draft:
    heading: _Heading | None  # None: the text before the first heading
    page_from: int
    page_to: int
    lines: list[str]


# --- finding headings -------------------------------------------------------------------------


def _hash_count(line: str) -> int:
    match = _HASHES.match(line.strip())
    return len(match[1]) if match else 0


def _plain_title(line: str) -> str:
    match = _HASHES.match(line.strip())
    text = match["title"] if match else line
    return " ".join(text.replace("**", "").strip(" \t_*#").split())


def _toc_headings(lines: Sequence[str], toc: list[TocEntry]) -> list[TocEntry | None]:
    """The contents entry each line is the heading of; table rows never are."""
    return [None if line.lstrip().startswith("|") else heading_match(line, toc) for line in lines]


def _clean_line(line: str) -> str:
    """The heading line without `#` and bold marks (`**2.1.1** **Title**` -> `2.1.1 Title`)."""
    return " ".join(_LEADING_HASHES.sub("", line.strip()).replace("**", "").split())


def _beyond_toc(line: str, titles: dict[str, str], confirmed: set[str]) -> _Heading | None:
    """Rules (b) and (c) of decision 51 for a line like `## 2.1.1 Navigation`.

    The line is a `#` heading or made only of bold runs, and its title is short and not a
    sentence. A single-part number qualifies only as a `#` heading with a contents title (b).
    """
    stripped = line.strip()
    hashed = stripped.startswith("#")
    if not hashed and not _BOLD_RUNS.fullmatch(stripped):
        return None
    match = _SECTION_LINE.match(_clean_line(line))
    if match is None:
        return None
    number, title = match["number"], match["title"]
    if title.endswith((".", "!")) or len(title.split()) > _MAX_TITLE_WORDS:
        return None
    parts = number.count(".") + 1
    if (toc_title := titles.get(normalise_heading_text(title))) is not None and (
        parts > 1 or hashed
    ):
        return _Heading(number, toc_title, parts, "b")
    if parts > 1 and number.rpartition(".")[0] in confirmed:
        return _Heading(number, title, parts, "c")
    return None


def _headings_numbered(lines: Sequence[str], toc: list[TocEntry]) -> list[_Heading | None]:
    """Decision 51: TOC match (a), outdated TOC number (b), level beyond the TOC (c); first only."""
    titles = {normalise_heading_text(entry.title): entry.title for entry in reversed(toc)}
    confirmed: set[str] = set()
    seen: set[tuple[str | None, str]] = set()
    result: list[_Heading | None] = []
    for line, entry in zip(lines, _toc_headings(lines, toc), strict=True):
        heading = (
            _Heading(entry.number, entry.title, entry.level, "a")
            if entry
            else None
            if line.lstrip().startswith("|")
            else _beyond_toc(line, titles, confirmed)
        )
        if heading is not None:
            key = (heading.number, normalise_heading_text(heading.title))
            if key in seen:
                heading = None
            else:
                seen.add(key)
                if heading.number:
                    confirmed.add(heading.number)
        result.append(heading)
    return result


def _headings_unnumbered(lines: Sequence[str], toc: list[TocEntry]) -> list[_Heading | None]:
    """Level = `#` count shifted so the smallest is 1; a bold-only line keeps the previous level."""
    matched = _toc_headings(lines, toc)
    counts = [_hash_count(line) for line, entry in zip(lines, matched, strict=True) if entry]
    smallest = min((count for count in counts if count), default=1)
    result: list[_Heading | None] = []
    seen: set[str] = set()
    previous = 1
    for line, entry in zip(lines, matched, strict=True):
        if entry is None or entry.title in seen:  # a later repeat of a title is body text
            result.append(None)
            continue
        seen.add(entry.title)
        hashes = _hash_count(line)
        level = hashes - smallest + 1 if hashes else previous
        previous = level
        result.append(_Heading(None, entry.title, level))
    return result


def _headings_plain(lines: Sequence[str]) -> list[_Heading | None]:
    result: list[_Heading | None] = []
    for line in lines:
        hashes = _hash_count(line)
        title = _plain_title(line) if hashes else ""
        result.append(_Heading(None, title, hashes) if title else None)
    return result


def _find_headings(lines: Sequence[str], toc: list[TocEntry]) -> list[_Heading | None]:
    if not toc:
        return _headings_plain(lines)
    if any(entry.number for entry in toc):
        return _headings_numbered(lines, toc)
    return _headings_unnumbered(lines, toc)


# --- building sections ------------------------------------------------------------------------


def _drafts(pages: Sequence[tuple[int, str]], toc: list[TocEntry]) -> list[_Draft]:
    numbered = [(number, line) for number, markdown in pages for line in markdown.split("\n")]
    headings = _find_headings([line for _, line in numbered], toc)
    drafts: list[_Draft] = []
    for (page, line), heading in zip(numbered, headings, strict=True):
        if heading is not None:
            drafts.append(_Draft(heading, page, page, []))
            continue
        if not drafts:
            drafts.append(_Draft(None, page, page, []))
        drafts[-1].lines.append(line)
        if line.strip():
            drafts[-1].page_to = page
    return drafts


def _body_tokens(body: str) -> int:
    return count_tokens(_MARKER.sub("", body).strip())


def _label(heading: _Heading) -> str:
    return f"{heading.number} {heading.title}" if heading.number else heading.title


def _path(ancestors: Sequence[_Heading], module_name: str) -> str:
    return " > ".join([_ROOT, module_name, *(_label(h) for h in ancestors)])


def build_sections(
    pages: Sequence[tuple[int, str]], toc: list[TocEntry], module_name: str
) -> list[Section]:
    """Sections of the body pages `(page number, cleaned markdown)`, in reading order."""
    sections: list[Section] = []
    ancestors: list[_Heading] = []
    for draft in _drafts(pages, toc):
        body = "\n".join(draft.lines).strip("\n")
        heading = draft.heading
        if heading is None:  # text before the first heading
            heading = _Heading(None, "Overview", 1)
            path = _path([heading], module_name)
        else:
            while ancestors and ancestors[-1].level >= heading.level:
                ancestors.pop()
            ancestors.append(heading)
            path = _path(ancestors, module_name)
        if _body_tokens(body) < HEADING_ONLY_TOKENS:
            continue
        sections.append(
            Section(
                heading.number,
                heading.title,
                heading.level,
                path,
                body,
                draft.page_from,
                draft.page_to,
            )
        )
    return sections


# --- splitting --------------------------------------------------------------------------------


def _is_boundary(line: str) -> bool:
    return bool(_STEP.match(line) or _BOLD_HEADING.match(line))


def _step_blocks(text: str) -> list[str]:
    """Blocks starting at a numbered step or bold sub-heading; a sub-heading keeps what follows."""
    blocks: list[list[str]] = [[]]
    for line in text.split("\n"):
        pending_heading = all(
            not item.strip() or _BOLD_HEADING.match(item) for item in blocks[-1]
        ) and any(item.strip() for item in blocks[-1])
        if _is_boundary(line) and any(item.strip() for item in blocks[-1]) and not pending_heading:
            blocks.append([])
        blocks[-1].append(line)
    return [block for block in ("\n".join(lines).strip("\n") for lines in blocks) if block]


def _paragraphs(text: str) -> list[str]:
    return [part.strip() for part in _PARAGRAPH_BREAK.split(text) if part.strip()]


def _sentences(text: str) -> list[str]:
    return [part for part in _SENTENCE_END.split(text) if part]


def _words(text: str) -> list[str]:
    return text.split()


_LEVELS: tuple[tuple[Callable[[str], list[str]], str], ...] = (
    (_step_blocks, "\n\n"),
    (_paragraphs, "\n\n"),
    (_sentences, " "),
    (_words, " "),
)


def _halves(text: str, fits: Callable[[str], bool]) -> list[str]:
    """Last resort for a single word that alone is over the limit; never cuts an image marker."""
    if fits(text) or len(text) < 2:
        return [text]
    cut = _cut_outside_markers(text)
    if cut is None:
        return [text]
    return _halves(text[:cut], fits) + _halves(text[cut:], fits)


def _cut_outside_markers(text: str) -> int | None:
    """The index nearest the middle that is not inside an `[[IMG:..]]` marker, if any."""
    middle = len(text) // 2
    for marker in _MARKER.finditer(text):
        if marker.start() < middle < marker.end():
            options = [i for i in (marker.start(), marker.end()) if 0 < i < len(text)]
            return min(options, key=lambda i: abs(i - middle), default=None)
    return middle


def _pack(
    units: list[str],
    separator: str,
    fits: Callable[[str], bool],
    split_unit: Callable[[str], list[str]],
) -> list[str]:
    packed: list[str] = []
    current: list[str] = []
    for unit in units:
        if not fits(unit):
            if current:
                packed.append(separator.join(current))
                current = []
            packed.extend(split_unit(unit))
        elif current and not fits(separator.join([*current, unit])):
            packed.append(separator.join(current))
            current = [unit]
        else:
            current.append(unit)
    if current:
        packed.append(separator.join(current))
    return packed


def _split(text: str, level: int, fits: Callable[[str], bool]) -> list[str]:
    if fits(text):
        return [text]
    if level >= len(_LEVELS):
        return _halves(text, fits)
    splitter, separator = _LEVELS[level]
    units = splitter(text)
    if len(units) <= 1:
        return _split(text, level + 1, fits)
    return _pack(units, separator, fits, lambda unit: _split(unit, level + 1, fits))


def split_section(section: Section, max_tokens: int) -> list[Piece]:
    """The section as pieces whose `heading_path + "\\n" + text` is at most `max_tokens` tokens."""
    prefix = section.heading_path + "\n"
    if count_tokens(prefix) >= max_tokens:
        raise ValueError(f"heading path alone fills the {max_tokens}-token limit: {prefix!r}")

    def fits(text: str) -> bool:
        return count_tokens(prefix + text) <= max_tokens

    return [
        Piece(section, text, part)
        for part, text in enumerate(_split(section.body, 0, fits), start=1)
    ]


# --- note boxes and cross references ----------------------------------------------------------


def _cell(row: str) -> str | None:
    """The text of a one-cell table row, or None if the row has several cells."""
    inner = row.strip()[1:]
    inner = inner[:-1] if inner.endswith("|") else inner
    if "|" in inner:
        return None
    return " ".join(_LINE_BREAK.sub(" ", inner).split())


def _note_paragraph(rows: list[str]) -> str | None:
    """`Note: ...` for a table that is one cell wide, else None."""
    cells: list[str] = []
    for row in rows:
        if _TABLE_SEPARATOR.match(row) and "-" in row:
            continue
        cell = _cell(row)
        if cell is None:
            return None
        cells.append(cell)
    if cells and cells[0].strip("*_: ").casefold() == "note":
        cells = cells[1:]
    content = [cell for cell in cells if cell]
    if len(content) != 1:  # a box has one cell; a one-column table with several rows is data
        return None
    text = _NOTE_PREFIX.sub("", content[0]).strip()
    return f"Note: {text}" if text else None


def inline_note_tables(markdown: str) -> str:
    """Single-cell tables (NOTE boxes) become plain `Note: ...` paragraphs (spec §4.4)."""
    out: list[str] = []
    table: list[str] = []

    def flush() -> None:
        if table:
            paragraph = _note_paragraph(table)
            out.extend(table if paragraph is None else [paragraph])
            table.clear()

    for line in markdown.split("\n"):
        if line.lstrip().startswith("|"):
            table.append(line)
        else:
            flush()
            out.append(line)
    flush()
    return "\n".join(out)


def find_document_links(text: str) -> list[tuple[str, str]]:
    """`(target_code, sentence)` for each `Refer to the Document HBS-HRM-XXX`, once per code."""
    links: dict[str, str] = {}
    for sentence in re.split(r"(?<=[.!?])\s+|\n[ \t]*\n", text):
        for match in _DOCUMENT_LINK.finditer(sentence):
            links.setdefault(match[1], " ".join(sentence.split()))
    return list(links.items())
