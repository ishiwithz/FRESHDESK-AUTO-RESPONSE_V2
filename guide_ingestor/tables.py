"""Special tables: error-message tables and large parameter tables (spec §4.4, decisions 45, 49).

`section_kind` says how a section is chunked:

- `"error_messages"` when its body holds an error-message table (decision 49): a markdown table
  whose header is exactly `Page | Message`, `Screen | Message` or `Message` (bold marks ignored);
  or when its title is an error-message heading such as `Error and Information Messages` or
  `System Messages` (`is_error_heading`, owner decision 2026-10-11), table or not.
  `error_message_chunks` then gives one chunk per screen, one message per line, no pipes.
- `"table_rows"` when the section is over the token limit and mostly one table: the largest table
  carries at least `TABLE_SHARE` of the body's tokens. `table_row_chunks` then gives chunks of up
  to `ROWS_PER_CHUNK` rows, each repeating the header. Text outside that table is not part of those
  chunks; `text_outside_table` returns it as a section the caller sends through `split_section`.
- `"section"` otherwise (including tables with other columns, such as `Page | Event | Message`).

The converter writes one markdown table per PDF page, so a table can arrive as several blocks that
touch each other (only blank lines between them), sometimes repeating the header and sometimes
starting with a data row. Blocks of the same width are therefore read as one table.

A merged cell is repeated in every column it spans and a bare column is named `ColN`.
`normalise_table_blocks` (R21, decision 49) removes that: in each table block it drops, one at a
time, every column whose cell in each row is empty or inside an adjacent cell of that row, and the
header rows repeated on later pages, so no text is lost. All four public functions apply it first.

An error-message section without an error table (the converter often keeps only the header row
of the PDF table, or none) is read line by line: each line is a message, a bold or `#` line names
the screen that follows, and lines of column labels (`Page`, `Message`), NOTE boxes and empty
lines are not messages.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Literal

from guide_ingestor.sections import Section, count_tokens
from kb_core.text import normalise_heading_text, normalise_typography

MAX_CHUNK_TOKENS = 800
ROWS_PER_CHUNK = 10  # decision 45
TABLE_SHARE = 0.6  # the main table's share of the section's tokens for "mostly one table"

type SectionKind = Literal["error_messages", "table_rows", "section"]

_ERROR_HEADERS = frozenset({("page", "message"), ("screen", "message"), ("message",)})
# Titles of error-message sections (decision 49, owner 2026-10-11), after `normalise_heading_text`.
# Measured in the guides: `Error and Information Messages`, `Error and Alert Message(s)` and
# `System Messages`; generic labels such as `Error Messages` or `Validation Messages` match too.
_ERROR_TITLE = re.compile(
    r"(?:(?:errors?|information|alerts?|system|warnings?|validation)\s+(?:(?:and|&)\s+)?)+"
    r"messages?"
)
# Words of a column-label line or row (`Page`, `Page Message`, `Reference | Event | Message`).
_COLUMN_LABELS = frozenset({"page", "screen", "name", "reference", "event", "message", "messages"})
_SCREEN_COLUMNS = frozenset({"page", "screen", "page name", "screen name"})
_BOLD_LINE = re.compile(r"(?:\*\*[^*]+\*\*\s*)+")
_HASH_LINE = re.compile(r"#{1,6}\s+\S.*")
_NOTE_LINE = re.compile(r"[*_\s]*note[*_\s]*:[*_\s]*", re.IGNORECASE)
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
    """Header names without the blank and `ColN` ones."""
    return tuple(
        key for cell, key in zip(row.cells, _header_key(row), strict=True) if not _is_blank(cell)
    )


# --- column collapse (R21) --------------------------------------------------------------------


def _plain(cell: str) -> str:
    """A cell's text for comparing: no `<br>`, highlight tags or bold marks; `ColN` is empty."""
    text = _HIGHLIGHT_TAG.sub("", _BREAK.sub(" ", cell)).replace("**", "")
    text = " ".join(text.split())
    return "" if _PLACEHOLDER.fullmatch(text) else text


def _neighbours(index: int, width: int) -> list[int]:
    return [k for k in (index - 1, index + 1) if 0 <= k < width]


def _is_redundant(texts: list[list[str]], column: int) -> bool:
    """Every row's cell here is empty or inside an adjacent cell of that row (the header may
    instead hand its text to an empty neighbouring header)."""
    near = _neighbours(column, len(texts[0]))
    for index, row in enumerate(texts):
        if not row[column] or any(row[column] in row[k] for k in near):
            continue
        if index == 0 and any(not row[k] for k in near):
            continue
        return False
    return True


def _drop_column(grid: list[list[str]], texts: list[list[str]], column: int) -> None:
    near = _neighbours(column, len(texts[0]))
    header, plain = grid[0][column], texts[0][column]
    if plain and not any(plain in texts[0][k] for k in near):
        target = next(k for k in near if not texts[0][k])
        grid[0][target], texts[0][target] = header, plain
    for rows in (grid, texts):
        for row in rows:
            del row[column]


def _collapse_columns(grid: list[list[str]]) -> tuple[list[list[str]], list[int]]:
    """Drops redundant columns one at a time (so text is only removed while a neighbour holds
    it), then repeated header rows, until nothing changes. Also returns the surviving row numbers.
    """
    texts = [[_plain(cell) for cell in row] for row in grid]
    alive = list(range(len(grid)))
    changed = True
    while changed:
        changed = False
        for column in range(len(texts[0])):
            if len(texts[0]) > 1 and _is_redundant(texts, column):
                _drop_column(grid, texts, column)
                changed = True
                break
        for index in reversed(range(1, len(texts))):
            if any(texts[0]) and texts[index] == texts[0]:
                del grid[index], texts[index], alive[index]
                changed = True
    return grid, alive


def _normalise_segment(block: list[str]) -> list[str]:
    parsed = [_row(line) for line in block]
    data = [row.cells for row in parsed if not _is_separator(row)]
    if len(data) == len(parsed) or not data or len({len(cells) for cells in data}) != 1:
        return block  # no separator line (not a table with a header), or rows of unequal width
    grid, alive = _collapse_columns([list(cells) for cells in data])
    if len(alive) == len(data) and len(grid[0]) == len(data[0]):
        return block
    separator = "|" + "|".join("---" for _ in grid[0]) + "|"
    out: list[str] = []
    row_number = -1
    for row in parsed:
        if _is_separator(row):
            if not out or out[-1] != separator:
                out.append(separator)
            continue
        row_number += 1
        if row_number in alive:
            out.append("|" + "|".join(grid[alive.index(row_number)]) + "|")
    return out


def _segments(block: list[str]) -> list[list[str]]:
    """Splits a block where a new header row (the line above a separator) starts: the converter
    puts the tables of consecutive pages, each with its own width, right after one another."""
    starts = {0}
    for index, line in enumerate(block):
        if _is_separator(_row(line)):
            starts.add(max(index - 1, 0))
    cuts = [*sorted(starts), len(block)]
    return [block[a:b] for a, b in pairwise(cuts)]


def _normalise_block(block: list[str]) -> list[str]:
    return [line for segment in _segments(block) for line in _normalise_segment(segment)]


def normalise_table_blocks(markdown: str) -> str:
    """Each table block (`|` lines with a separator) loses its redundant columns and repeated
    header rows; the text of every dropped cell is still in a neighbouring cell. Idempotent."""
    lines = markdown.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        if not _is_table_line(lines[index]):
            out.append(lines[index])
            index += 1
            continue
        end = index
        while end < len(lines) and _is_table_line(lines[end]):
            end += 1
        out.extend(_normalise_block(lines[index:end]))
        index = end
    return "\n".join(out)


def _prepared(section: Section) -> Section:
    return replace(section, body=normalise_table_blocks(section.body))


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


def is_error_heading(title: str) -> bool:
    """`Error and Information Messages`, `System Messages` and the like (decision 49)."""
    return bool(_ERROR_TITLE.fullmatch(normalise_heading_text(title)))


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
    section = _prepared(section)
    lines = section.body.split("\n")
    tables = _find_tables(lines)
    if is_error_heading(section.title) or any(_is_error_table(table) for table in tables):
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
        self._run = 0  # messages the current screen got since it became current

    def add(self, messages: list[str]) -> None:
        if messages:
            self.by_screen.setdefault(self.current, []).extend(messages)
            self._run += len(messages)

    def _switch(self, screen: str) -> None:
        if screen != self.current:
            self.current = screen
            self._run = 0

    def _continue_name(self, rest: str) -> None:
        """The current screen's name goes on with `rest`; its messages since it became current
        move with it (a wrapped screen cell that the converter split over two rows)."""
        messages = self.by_screen.get(self.current, [])
        moved = messages[len(messages) - self._run :]
        del messages[len(messages) - self._run :]
        if not messages:
            self.by_screen.pop(self.current, None)
        self.current = f"{self.current} {rest}"
        self._run = 0
        self.add(moved)

    def add_row(self, row: _Row, message_column: int) -> None:
        """Left of the message column the first filled cell names the screen; right of it (a
        merged cell is repeated there) the first filled cell is the message. A row that is not as
        wide as the error table (a later page, collapsed on its own) has its message last: -1.
        A row whose message repeats its screen cell holds the second line of the screen cell above.
        """
        if message_column < 0:
            message_column = len(row.cells) - 1
        if len(row.cells) <= message_column:  # a short row: its last cell is the message
            self.add(_messages(row.cells[-1]))
            return
        page = next((c for c in row.cells[:message_column] if not _is_blank(c)), "")
        message = next((c for c in row.cells[message_column:] if not _is_blank(c)), "")
        screen = _clean(_BREAK.sub(" ", page))
        if screen and _clean(_BREAK.sub(" ", message)) == screen:
            self._continue_name(screen)
            return
        if screen:
            self._switch(screen)
        self.add(_messages(message))

    def add_paragraph(self, text: str) -> None:
        """Text outside a table row: one message per sentence of each `<br>`-separated message."""
        if _NO_TEXT.match(text):
            return
        for message in _messages(text.replace("\n", " ")):
            self.add([part for part in _SENTENCE_BOUNDARY.split(message) if part])

    def add_text(self, lines: list[str], *, per_line: bool = False) -> None:
        """Text outside table rows: by paragraph (next to an error table), or `per_line` in a
        section without one, where each line is a message (`add_line`)."""
        if per_line:
            for line in lines:
                self.add_line(line)
            return
        for paragraph in _PARAGRAPH_BREAK.split("\n".join(lines)):
            self.add_paragraph(paragraph)

    def add_line(self, line: str) -> None:
        """One line of an error-message section without an error table: a bold or `#` line
        names the next screen, a NOTE box stays one `Note:` line, a line of column labels or
        without text is skipped; any other line is a message (one per sentence)."""
        text = line.strip()
        if _NO_TEXT.match(text) or _is_column_labels(text):
            return
        heading = _clean(text.lstrip("#"))
        if (_BOLD_LINE.fullmatch(text) or _HASH_LINE.fullmatch(text)) and not heading.endswith(
            (".", "!", "?")
        ):  # a bold sentence is a message
            if heading:
                self._switch(heading)
            return
        if note := _NOTE_LINE.match(text):
            if body := _clean(_BREAK.sub(" ", text[note.end() :])):
                self.add([f"Note: {body}"])
            return
        self.add_paragraph(text)

    def add_listed_table(self, table: _Table) -> None:
        """A table in an error-message section without an error table. With a `Message` column
        in its header, each row's message cell is a message, its Page/Screen cell names the
        screen and its other cells (an event, a reference) are kept as one line before it.
        Otherwise each row is one line. Rows of column labels are skipped."""
        names = _header_key(table.header)
        message = next((i for i, key in enumerate(names) if key == "message"), None)
        screen = next((i for i, key in enumerate(names) if key in _SCREEN_COLUMNS), None)
        for row in (table.header, *table.rows):
            cells = [_BREAK.sub(" ", cell) if not _is_blank(cell) else "" for cell in row.cells]
            if not any(cells) or _is_column_labels(" ".join(cells)):
                continue
            if message is None or len(cells) != len(names):
                self.add_paragraph(" ".join(cell for cell in cells if cell))
                continue
            if screen is not None and (name := _clean(cells[screen])):
                self._switch(name)
            context = " ".join(c for i, c in enumerate(cells) if i not in (message, screen) and c)
            if context := _clean(context):
                self.add([context])
            self.add(_messages(row.cells[message]))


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
        elif not width or "message" in _column_names(table.header):
            for row in rows:  # another kind of table: its text is kept as plain messages
                screens.add_paragraph(" ".join(cell for cell in row.cells if cell))
            continue
        for row in rows:
            screens.add_row(row, message_column if len(row.cells) == width else -1)
    screens.add_text(lines[position:])
    return screens


def _is_column_labels(text: str) -> bool:
    """A line or row made only of column names such as `Page`, `Message` or `Event`."""
    words = normalise_heading_text(_BREAK.sub(" ", text)).split()
    return bool(words) and set(words) <= _COLUMN_LABELS


def _collect_listed_screens(section: Section) -> _Screens:
    """An error-message section without an error table (decision 49, owner 2026-10-11): the
    screen is the section title until a bold or `#` sub-heading (or a Page/Screen cell) names
    another one; each line is a message."""
    lines = section.body.split("\n")
    screens = _Screens(_clean(section.title))
    position = 0
    for table in _find_tables(lines):
        screens.add_text(lines[position : table.start], per_line=True)
        position = table.end
        screens.add_listed_table(table)
    screens.add_text(lines[position:], per_line=True)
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
    """One chunk per screen (more only if a screen's messages exceed `max_tokens`).

    A section with an error table is read by its rows; a section whose title is an error-message
    heading but that has no error table is read line by line.
    """
    section = _prepared(section)
    lines = section.body.split("\n")
    if any(_is_error_table(table) for table in _find_tables(lines)):
        screens = _collect_screens(section)
    elif is_error_heading(section.title):
        screens = _collect_listed_screens(section)
    else:
        return []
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
    section = _prepared(section)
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
    section = _prepared(section)
    lines = section.body.split("\n")
    table = _main_table(section, lines, _find_tables(lines))
    if table is None:
        return None
    parts = ["\n".join(lines[: table.start]).strip(), "\n".join(lines[table.end :]).strip()]
    body = "\n\n".join(part for part in parts if part)
    return replace(section, body=body) if body else None
