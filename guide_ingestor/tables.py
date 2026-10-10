"""Special tables: error-message tables and large parameter tables (spec §4.4, decisions 45, 49).

`section_kind` says how a section is chunked:

- `"error_messages"` when its body holds an error-message table (decision 49): a markdown table
  whose header is exactly `Page | Message`, `Screen | Message` or `Message` (bold marks ignored).
  `error_message_chunks` then gives one chunk per screen, one message per line, no pipes.
- `"table_rows"` when the section is over the token limit and mostly one table: the largest table
  carries at least `TABLE_SHARE` of the body's tokens. `table_row_chunks` then gives chunks of up
  to `ROWS_PER_CHUNK` rows, each repeating the header. Text outside that table is not part of those
  chunks; `text_outside_table` returns it as a section the caller sends through `split_section`.
- `"section"` otherwise (including tables with other columns, such as `Page | Event | Message`).

The converter writes one markdown table per PDF page, so a table can arrive as several blocks that
touch each other (only blank lines between them), sometimes repeating the header and sometimes
starting with a data row. Blocks of the same width are therefore read as one table. A merged cell
is repeated in every column it spans and a bare column is named `ColN`; header names ignore both
(`Col1 | Page | Col3 | Col4 | Message | Col6` is a `Page | Message` table).

A guide whose error list arrives as plain paragraphs under a bare `Message` line, with no table
at all, is an ordinary section: only markdown tables are recognised.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from guide_ingestor.sections import Section, count_tokens
from kb_core.text import normalise_typography

MAX_CHUNK_TOKENS = 800
ROWS_PER_CHUNK = 10  # decision 45
TABLE_SHARE = 0.6  # the main table's share of the section's tokens for "mostly one table"

type SectionKind = Literal["error_messages", "table_rows", "section"]

_ERROR_HEADERS = frozenset({("page", "message"), ("screen", "message"), ("message",)})
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_SEPARATOR_CELL = re.compile(r":?-+:?")
_BREAK = re.compile(r"\s*<br\s*/?>\s*", re.IGNORECASE)
_PLACEHOLDER = re.compile(r"Col\d+")
_HIGHLIGHT_TAG = re.compile(r"</?mark>")
_IMAGE_MARKER = re.compile(r"\[\[IMG:\d+:\d+\]\]")
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[])")
_NO_TEXT = re.compile(r"^[\s\-_*#|]*$")
_TERMINATORS = (".", "!", "?", ":")
# Units for cutting an oversized table cell: sentences (a `<br>` also ends one), then words.
_CELL_UNITS = (
    re.compile(r".+?(?:(?<=[.!?])\s+|<br\s*/?>\s*|$)", re.DOTALL),
    re.compile(r"\S+\s*"),
)
_TRAILING_BREAKS = re.compile(r"(?:\s*<br\s*/?>)+\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class TableChunk:
    chunk_type: Literal["error_messages", "table_rows"]
    heading_path: str
    text: str
    screen: str | None


@dataclass(frozen=True)
class _Row:
    line: str
    cells: tuple[str, ...]


@dataclass(frozen=True)
class _Table:
    start: int  # first line of the table in the body's lines
    end: int  # one past its last line
    header: _Row
    rows: tuple[_Row, ...]  # data rows: no separator lines, no repeated header rows


# --- reading tables ---------------------------------------------------------------------------


def _is_table_line(line: str) -> bool:
    return line.lstrip().startswith("|")


def _row(line: str) -> _Row:
    inner = line.strip()[1:]
    if inner.endswith("|") and not inner.endswith("\\|"):
        inner = inner[:-1]
    return _Row(line.strip(), tuple(cell.strip() for cell in _CELL_SPLIT.split(inner)))


def _is_separator(row: _Row) -> bool:
    return all(_SEPARATOR_CELL.fullmatch(cell) for cell in row.cells)


def _header_key(row: _Row) -> tuple[str, ...]:
    return tuple(" ".join(cell.replace("*", "").split()).casefold() for cell in row.cells)


def _is_blank(cell: str) -> bool:
    """Empty, only line breaks, or a `ColN` label the converter gives a column without a name."""
    return not _BREAK.sub("", cell).strip() or bool(_PLACEHOLDER.fullmatch(cell.strip()))


def _column_names(row: _Row) -> tuple[str, ...]:
    """Header names without blanks and without the repeats a merged header cell leaves."""
    names = [
        key for cell, key in zip(row.cells, _header_key(row), strict=True) if not _is_blank(cell)
    ]
    return tuple(name for index, name in enumerate(names) if index == 0 or name != names[index - 1])


def _next_table_line(lines: list[str], index: int, width: int) -> int | None:
    """The table line of the given width after the blank lines from `index`, if that is next."""
    while index < len(lines) and not lines[index].strip():
        index += 1
    if (
        index < len(lines)
        and _is_table_line(lines[index])
        and len(_row(lines[index]).cells) == width
    ):
        return index
    return None


def _read_table(lines: list[str], start: int) -> _Table:
    header = _row(lines[start])
    width = len(header.cells)
    key = _header_key(header)
    rows: list[_Row] = []
    index = start + 1
    end = index
    while index < len(lines):
        if _is_table_line(lines[index]):
            row = _row(lines[index])
            if not _is_separator(row) and _header_key(row) != key:
                rows.append(row)
            index += 1
            end = index
        elif (bridged := _next_table_line(lines, index, width)) is not None:
            index = bridged  # a page break between two parts of one table
        else:
            break
    return _Table(start, end, header, tuple(rows))


def _find_tables(lines: list[str]) -> list[_Table]:
    tables: list[_Table] = []
    index = 0
    while index < len(lines):
        if _is_table_line(lines[index]):
            tables.append(_read_table(lines, index))
            index = tables[-1].end
        else:
            index += 1
    return tables


def _is_error_table(table: _Table) -> bool:
    return _column_names(table.header) in _ERROR_HEADERS


def _body_tokens(body: str) -> int:
    return count_tokens(_IMAGE_MARKER.sub("", body).strip())


def _main_table(section: Section, lines: list[str], tables: list[_Table]) -> _Table | None:
    """The largest table with data rows, if it carries `TABLE_SHARE` of the section's tokens."""
    sized = [
        (count_tokens("\n".join(lines[table.start : table.end]).strip()), table)
        for table in tables
        if table.rows
    ]
    if not sized:
        return None
    tokens, table = max(sized, key=lambda item: item[0])
    return table if tokens >= TABLE_SHARE * _body_tokens(section.body) else None


def section_kind(section: Section, max_tokens: int) -> SectionKind:
    """How the section is chunked: error messages, table rows, or as an ordinary section."""
    lines = section.body.split("\n")
    tables = _find_tables(lines)
    if any(_is_error_table(table) for table in tables):
        return "error_messages"
    too_long = count_tokens(section.heading_path + "\n" + section.body) > max_tokens
    if too_long and _main_table(section, lines, tables) is not None:
        return "table_rows"
    return "section"


# --- error messages ---------------------------------------------------------------------------


def _clean(text: str) -> str:
    plain = _HIGHLIGHT_TAG.sub("", _IMAGE_MARKER.sub("", text)).replace("**", "")
    return " ".join(normalise_typography(plain).split())


def _join_fragments(fragments: list[str]) -> list[str]:
    """A fragment without a final `. ! ? :` followed by a lower-case one is a wrapped message.

    A fragment starting with `@` (a placeholder such as `@parameter`) counts as lower case.
    """
    messages: list[str] = []
    for fragment in fragments:
        continues = fragment[:1].islower() or fragment[:1] == "@"
        if messages and not messages[-1].endswith(_TERMINATORS) and continues:
            messages[-1] = f"{messages[-1]} {fragment}"
        else:
            messages.append(fragment)
    return messages


def _messages(text: str) -> list[str]:
    fragments = [_clean(part) for part in _BREAK.split(text)]
    return _join_fragments([fragment for fragment in fragments if fragment])


def _message_column(header: _Row) -> int:
    return next(i for i, key in enumerate(_header_key(header)) if key == "message")


class _Screens:
    """Messages per screen, in order of first appearance; the current screen takes new ones."""

    def __init__(self, first_screen: str) -> None:
        self.current = first_screen
        self.by_screen: dict[str, list[str]] = {}

    def add(self, messages: list[str]) -> None:
        if messages:
            self.by_screen.setdefault(self.current, []).extend(messages)

    def add_row(self, row: _Row, message_column: int) -> None:
        """Left of the message column the first filled cell names the screen; right of it (a
        merged cell is repeated there) the first filled cell is the message."""
        if len(row.cells) <= message_column:  # a short row: its last cell is the message
            self.add(_messages(row.cells[-1]))
            return
        page = next((c for c in row.cells[:message_column] if not _is_blank(c)), "")
        if screen := _clean(_BREAK.sub(" ", page)):
            self.current = screen
        message = next((c for c in row.cells[message_column:] if not _is_blank(c)), "")
        self.add(_messages(message))

    def add_paragraph(self, text: str) -> None:
        """Text outside a table row: one message per sentence of each `<br>`-separated message."""
        if _NO_TEXT.match(text):
            return
        for message in _messages(text.replace("\n", " ")):
            self.add([part for part in _SENTENCE_BOUNDARY.split(message) if part])

    def add_text(self, lines: list[str]) -> None:
        for paragraph in _PARAGRAPH_BREAK.split("\n".join(lines)):
            self.add_paragraph(paragraph)


def _collect_screens(section: Section) -> _Screens:
    lines = section.body.split("\n")
    screens = _Screens(_clean(section.title))
    width = 0  # columns of the error-message table once one has been seen
    message_column = 0
    position = 0
    for table in _find_tables(lines):
        screens.add_text(lines[position : table.start])
        position = table.end
        rows = [table.header, *table.rows]
        if _is_error_table(table):
            width = len(table.header.cells)
            message_column = _message_column(table.header)
            rows = rows[1:]  # the header
        elif not width or len(table.header.cells) != width:
            for row in rows:  # another kind of table: its text is kept as plain messages
                screens.add_paragraph(" ".join(cell for cell in row.cells if cell))
            continue
        for row in rows:
            screens.add_row(row, message_column)
    screens.add_text(lines[position:])
    return screens


def _screen_chunks(
    section: Section, screen: str, messages: list[str], max_tokens: int
) -> list[TableChunk]:
    path = f"{section.heading_path} > {screen}"
    head = f"Screen: {screen}"

    def fits(group: list[str]) -> bool:
        return count_tokens(path + "\n" + "\n".join([head, *group])) <= max_tokens

    groups: list[list[str]] = [[]]
    for message in _join_fragments(messages):  # a message can wrap from one table row to the next
        if groups[-1] and not fits([*groups[-1], message]):
            groups.append([])
        groups[-1].append(message)
    return [
        TableChunk("error_messages", path, "\n".join([head, *group]), screen) for group in groups
    ]


def error_message_chunks(section: Section, max_tokens: int = MAX_CHUNK_TOKENS) -> list[TableChunk]:
    """One chunk per screen (more only if a screen's messages exceed `max_tokens`)."""
    lines = section.body.split("\n")
    if not any(_is_error_table(table) for table in _find_tables(lines)):
        return []
    screens = _collect_screens(section)
    return [
        chunk
        for screen, messages in screens.by_screen.items()
        for chunk in _screen_chunks(section, screen, messages, max_tokens)
    ]


# --- large tables -----------------------------------------------------------------------------


def _cell_pieces(text: str, fits: Callable[[str], bool], level: int = 0) -> list[str]:
    """Cut a cell at sentences (a `<br>` ends one), then words; a longer word stays whole."""
    if fits(text) or level >= len(_CELL_UNITS):
        return [text]
    pieces: list[str] = []
    current = ""
    for unit in _CELL_UNITS[level].findall(text):
        if current and not fits(_TRAILING_BREAKS.sub("", (current + unit).strip())):
            pieces.append(_TRAILING_BREAKS.sub("", current.strip()))
            current = ""
        if not current and not fits(unit.strip()):
            pieces.extend(_cell_pieces(_TRAILING_BREAKS.sub("", unit.strip()), fits, level + 1))
            continue
        current += unit
    if current.strip():
        pieces.append(_TRAILING_BREAKS.sub("", current.strip()))
    return pieces


def _split_row(row: _Row, fits_rows: Callable[[list[str]], bool]) -> list[str]:
    """A row too long on its own becomes several rows that differ only in their longest cell."""
    cells = list(row.cells)
    longest = max(range(len(cells)), key=lambda i: count_tokens(cells[i]))

    def with_cell(text: str) -> str:
        return "|" + "|".join([*cells[:longest], text, *cells[longest + 1 :]]) + "|"

    pieces = _cell_pieces(cells[longest], lambda text: fits_rows([with_cell(text)]))
    return [with_cell(piece) for piece in pieces]


def table_row_chunks(section: Section, max_tokens: int) -> list[TableChunk]:
    """Groups of up to `ROWS_PER_CHUNK` rows, each with the header; `[]` unless `table_rows`."""
    lines = section.body.split("\n")
    table = _main_table(section, lines, _find_tables(lines))
    if table is None or section_kind(section, max_tokens) != "table_rows":
        return []
    header = table.header.line
    separator = "|" + "|".join("---" for _ in table.header.cells) + "|"
    prefix = section.heading_path + "\n"

    def fits(rows: list[str]) -> bool:
        return count_tokens(prefix + "\n".join([header, separator, *rows])) <= max_tokens

    groups: list[list[str]] = []
    current: list[str] = []
    for row in table.rows:
        for line in [row.line] if fits([row.line]) else _split_row(row, fits):
            if current and (len(current) >= ROWS_PER_CHUNK or not fits([*current, line])):
                groups.append(current)
                current = []
            current.append(line)
    if current:
        groups.append(current)
    return [
        TableChunk("table_rows", section.heading_path, "\n".join([header, separator, *rows]), None)
        for rows in groups
    ]


def text_outside_table(section: Section) -> Section | None:
    """The section without its main table, or None if no text is left (or there is no table).

    For a `table_rows` section: the caller chunks this with `split_section`, so lead-in and
    closing text is not lost.
    """
    lines = section.body.split("\n")
    table = _main_table(section, lines, _find_tables(lines))
    if table is None:
        return None
    parts = ["\n".join(lines[: table.start]).strip(), "\n".join(lines[table.end :]).strip()]
    body = "\n\n".join(part for part in parts if part)
    return replace(section, body=body) if body else None
