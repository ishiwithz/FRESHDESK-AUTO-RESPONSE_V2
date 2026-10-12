"""Tables pasted into a ticket (final review C1): cells are masked by their column header.

Payroll tickets paste rows from Excel and HR systems. Four layouts are read:
* cells joined by tabs (a line with two tabs or more, or two lines or more with tabs);
* Markdown rows, cells between "|" (a "|---|---|" line is skipped);
* space-aligned columns: two lines or more in a row, each with two or more runs of 2+ spaces;
* one cell per line under a header block, how an HTML table often reaches a plain-text body: two
  or more short header lines (no digits, at most four words), then the values row by row. Where
  the header block ends and the values begin is chosen so that the labelled columns hold the
  right sort of value (a number under "Emp No", a name under "Name").

The first row of a delimited block is its header when none of its cells holds a number. A cell is
masked by its column header:
* a number with 3 digits or more (currency marks allowed) is EMPLOYEE_ID under an employee label
  (Emp No, Employee ID/Code, Staff No, EPF No, Service No), DOB under a birth label, PHONE under a
  phone label, AMOUNT under a pay word or when it is grouped or has decimals, and NUMBER otherwise,
  except a year alone or a number under a count header (Days, Hours, Qty, ...);
* under an employee label, a one-token code with 3 digits or more ("E-1048") is EMPLOYEE_ID;
* one to four capitalised or ALL-CAPS words (an initial, a title or a particle such as "bin" or
  "dela" may come with them) under a header that names a person (Name, Employee Name, Full Name,
  Employee, Staff, Requester, Manager, ...) are a PERSON, at layer 4, so the allow-list rules for
  names apply. "Shift Name", "File Name" and the like name no person.
Dates, times and percentages are not numbers here, and the headers stay as they are. This module
only produces `Span`s; nothing is logged.
"""

import re
from dataclasses import dataclass

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

LAYER = 2
NAME_LAYER = 4
VERIFIED = False

_MAX_HEADER_WORDS = 4
_MAX_HEADER_CHARS = 40
_MAX_CELL_WORDS = 6
_MAX_CELL_CHARS = 60
_MAX_HEADER_LINES = 12
_MIN_DIGITS = 3
_MIN_PHONE_DIGITS = 7

_EMPLOYEE_LABEL = re.compile(
    r"\b(?:emp(?:loyee)?|staff|epf|service)\.?[ ._-]*"
    r"(?:no|nos|number|numbers|num|id|ids|code|codes|\#)(?!\w)"
    r"|^(?:emp(?:loyee)?|staff)\.?$",
    re.IGNORECASE,
)
_PAY_LABEL = re.compile(
    r"\b(?:salar(?:y|ies)|basic|allowances?|net|gross|bonus(?:es)?|pay|paid|payments?|wages?"
    r"|amounts?|increments?|arrears|deductions?|loans?|advances?|reimbursements?|claims?"
    r"|incentives?|commissions?|gratuity|contributions?|ot|overtime|earnings?|total|epf|etf"
    r"|tax|apit|paye|ctc|lkr|bdt|bnd|php|idr|mvr|usd|rs|tk)\b",
    re.IGNORECASE,
)
_BIRTH_LABEL = re.compile(r"\b(?:dob|d\.o\.b|date[ ]of[ ]birth|birth[ ]?date|birthday)\b", re.I)
_PHONE_LABEL = re.compile(
    r"\b(?:tel|telephone|phone|mobile|mob|cell|whatsapp|contact[ ]?(?:no|number))\b", re.I
)
_COUNT_LABEL = re.compile(
    r"\b(?:days?|hours?|hrs?|minutes?|mins?|count|qty|quantity|years?|months?|weeks?)\b", re.I
)
_PERSON_LABEL = re.compile(
    r"^(?:(?:employee|emp|staff|full|first|last|given|family|middle|preferred|display|person"
    r"|requester|approver|supervisor|manager|contact)[ ._-]*)?(?:names?|surname)$"
    r"|^names?[ ]of[ ](?:the[ ])?(?:employee|staff|person)$"
    r"|^(?:employee|staff|requester|approver|supervisor|(?:reporting[ ])?manager)$",
    re.IGNORECASE,
)

_CURRENCY = r"(?:Rs\.?|Tk\.?|Rf|Rp|[A-Za-z]{0,2}\$|₱|LKR|BDT|BND|PHP|IDR|MVR|USD)"
_NUMERIC = re.compile(
    rf"(?:{_CURRENCY}[ ]?)?[(+-]?\d(?:[\d,. ]*\d)?\)?(?:[ ]?{_CURRENCY})?(?:/[-=])?", re.I
)
_DATE = re.compile(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}")
_YEAR = re.compile(r"(?:19|20)\d{2}")
_GROUPED_OR_DECIMAL = re.compile(r"\d[,.]\d")
_CODE = re.compile(r"[\w/-]*\d[\w/-]*")
_DIGIT = re.compile(r"\d")
_LETTERS = re.compile(r"[^\W\d_]")

_CAPITALISED = re.compile(r"[A-ZÀ-ÖØ-Þ][^\W\d_]*(?:['\u2019-][^\W\d_]+)*\.?,?")
_INITIALS = re.compile(r"(?:[A-ZÀ-ÖØ-Þ]\.){1,3},?")
_PARTICLES = frozenset(
    {"bin", "binti", "bint", "ibn", "abu", "van", "von", "der", "den", "del", "dela", "della",
     "de", "da", "dos", "das", "la", "le", "y"}
)  # fmt: skip

_DELIMITED_ROW = {
    "tab": re.compile(r"\t"),
    "pipe": re.compile(r"\|"),
    "space": re.compile(r"[ ]{2,}|\t"),
}
_SPACE_RUN = re.compile(r"\S[ ]{2,}(?=\S)")
_SEPARATOR_CELL = re.compile(r":?-{2,}:?")


@dataclass(frozen=True)
class _Cell:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class _Column:
    """What a header says about the values under it."""

    employee: bool = False
    pay: bool = False
    birth: bool = False
    phone: bool = False
    count: bool = False
    person: bool = False

    @property
    def typed(self) -> bool:
        return self.employee or self.pay or self.birth or self.phone or self.person


_NO_COLUMN = _Column()


def _column(header: str) -> _Column:
    label = header.strip(" :*_`#").strip()
    return _Column(
        employee=bool(_EMPLOYEE_LABEL.search(label)),
        pay=bool(_PAY_LABEL.search(label)),
        birth=bool(_BIRTH_LABEL.search(label)),
        phone=bool(_PHONE_LABEL.search(label)),
        count=bool(_COUNT_LABEL.search(label)),
        person=bool(_PERSON_LABEL.match(label)),
    )


def _cell(text: str, start: int, end: int) -> _Cell:
    """The cell text[start:end] without the blanks around it."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return _Cell(start, end, text[start:end])


def _digits(value: str) -> int:
    return len(_DIGIT.findall(value))


def _is_number(value: str) -> bool:
    return (
        _NUMERIC.fullmatch(value) is not None
        and _DATE.fullmatch(value) is None
        and _digits(value) >= _MIN_DIGITS
    )


def _is_name(value: str) -> bool:
    """One to four capitalised or ALL-CAPS words, with initials, titles or particles around."""
    words = value.split()
    if not words or len(words) > _MAX_CELL_WORDS or _DIGIT.search(value):
        return False
    proper = 0
    for word in words:
        if word.casefold() in _PARTICLES:
            continue
        if _INITIALS.fullmatch(word):
            continue
        if not _CAPITALISED.fullmatch(word):
            return False
        proper += 1
    return 1 <= proper <= _MAX_HEADER_WORDS


def _kind(value: str, column: _Column) -> Kind | None:
    """The kind of a cell's value under this column, or None if it is not masked."""
    if column.person and _is_name(value):
        return "PERSON"
    if column.employee and " " not in value and _CODE.fullmatch(value) and _digits(value) >= 3:
        return "EMPLOYEE_ID"
    if column.birth and _DATE.fullmatch(value):
        return "DOB"
    if not _is_number(value):
        return None
    if column.employee:
        return "EMPLOYEE_ID"
    if column.phone and _digits(value) >= _MIN_PHONE_DIGITS:
        return "PHONE"
    if column.pay or _GROUPED_OR_DECIMAL.search(value):
        return "AMOUNT"
    if column.count or _YEAR.fullmatch(value):
        return None
    return "NUMBER"


def _span(cell: _Cell, column: _Column) -> Span | None:
    kind = _kind(cell.text, column)
    if kind is None:
        return None
    return Span(cell.start, cell.end, kind, NAME_LAYER if kind == "PERSON" else LAYER)


# delimited rows: tabs, pipes, aligned spaces


def _lines(text: str) -> list[tuple[int, int]]:
    """(start, end) of every line, without its line break."""
    lines = []
    start = 0
    for line in text.split("\n"):
        end = start + len(line)
        lines.append((start, end - 1 if line.endswith("\r") else end))
        start = end + 1
    return lines


def _row_style(line: str) -> str | None:
    if "\t" in line:
        return "tab"
    if line.count("|") >= 2:
        return "pipe"
    if len(_SPACE_RUN.findall(line)) >= 2:
        return "space"
    return None


def _cells(text: str, start: int, end: int, style: str) -> list[_Cell]:
    line = text[start:end]
    if style == "space":
        indent = len(line) - len(line.lstrip(" "))
        start += indent
        line = line.strip(" ")
    bounds = [start]
    for m in _DELIMITED_ROW[style].finditer(line):
        bounds += [start + m.start(), start + m.end()]
    bounds.append(start + len(line))
    cells = [_cell(text, bounds[i], bounds[i + 1]) for i in range(0, len(bounds), 2)]
    if style == "pipe":
        if line.lstrip().startswith("|"):
            cells = cells[1:]
        if line.rstrip().endswith("|"):
            cells = cells[:-1]
    return cells


def _is_separator(cells: list[_Cell]) -> bool:
    return bool(cells) and all(_SEPARATOR_CELL.fullmatch(c.text) for c in cells if c.text)


def _is_header(cells: list[_Cell]) -> bool:
    texts = [c.text for c in cells if c.text]
    return bool(texts) and all(_LETTERS.search(t) and not _is_number(t) for t in texts)


def _delimited_blocks(text: str, lines: list[tuple[int, int]]) -> list[list[list[_Cell]]]:
    """Rows of cells, block by block, for the lines that are table rows."""
    blocks: list[list[list[_Cell]]] = []
    style_of = [_row_style(text[a:b]) for a, b in lines]
    i = 0
    while i < len(lines):
        style = style_of[i]
        if style is None:
            i += 1
            continue
        j = i
        while j < len(lines) and style_of[j] == style:
            j += 1
        rows = [_cells(text, *lines[k], style) for k in range(i, j)]
        rows = [r for r in rows if not _is_separator(r)]
        wide = any(len(r) >= 3 for r in rows)  # two tabs, or three cells
        if len(rows) >= 2 or (style != "space" and wide):
            blocks.append(rows)
        i = j
    return blocks


def _delimited(text: str, lines: list[tuple[int, int]]) -> list[Span]:
    spans = []
    for rows in _delimited_blocks(text, lines):
        columns: list[_Column] = []
        if _is_header(rows[0]):
            columns = [_column(c.text) for c in rows[0]]
            rows = rows[1:]
        for row in rows:
            for index, cell in enumerate(row):
                column = columns[index] if index < len(columns) else _NO_COLUMN
                if cell.text and (span := _span(cell, column)) is not None:
                    spans.append(span)
    return spans


# one cell per line under a header block


def _is_header_line(text: str) -> bool:
    words = text.split()
    return (
        0 < len(words) <= _MAX_HEADER_WORDS
        and len(text) <= _MAX_HEADER_CHARS
        and not _DIGIT.search(text)
        and _row_style(text) is None
    )


def _is_cell_line(text: str) -> bool:
    words = text.split()
    return 0 < len(words) <= _MAX_CELL_WORDS and len(text) <= _MAX_CELL_CHARS


def _fits(value: str, column: _Column) -> bool:
    """Whether a value has the sort its typed column expects."""
    if column.person:
        return _is_name(value) or (column.employee and _kind(value, column) is not None)
    if column.employee or column.pay or column.phone:
        return _kind(value, column) is not None
    if column.birth:
        return _DATE.fullmatch(value) is not None
    return True


def _valid_rows(cells: list[_Cell], columns: list[_Column]) -> int:
    """How many rows from the first fit the typed columns (a short last row counts)."""
    width = len(columns)
    rows = 0
    for first in range(0, len(cells), width):
        row = cells[first : first + width]
        if not all(_fits(c.text, columns[k]) for k, c in enumerate(row) if columns[k].typed):
            break
        rows += 1
    return rows


def _stacked(text: str, lines: list[tuple[int, int]]) -> list[Span]:
    cells = [_cell(text, a, b) for a, b in lines]
    spans: list[Span] = []
    i = 0
    while i < len(cells):
        if not _is_header_line(cells[i].text):
            i += 1
            continue
        top = i
        while i < len(cells) and i - top < _MAX_HEADER_LINES and _is_header_line(cells[i].text):
            i += 1
        layout = _best_layout(cells, top, i)
        if layout is None:
            continue
        first, columns, used = layout
        width = len(columns)
        values = cells[first : first + used]
        for k, cell in enumerate(values):
            if (span := _span(cell, columns[k % width])) is not None:
                spans.append(span)
        i = max(i, first + len(values))
    return spans


def _best_layout(
    cells: list[_Cell], top: int, bottom: int
) -> tuple[int, list[_Column], int] | None:
    """(first value line, columns, value lines) of the header block in [top, bottom) that fits best.

    The values may start inside the block (a name in the first column looks like a header), so
    every split is tried; the one with the most typed columns, then the most rows, wins.
    """
    best: tuple[tuple[int, int, int], int, list[_Column], int] | None = None
    for end in range(bottom, top + 1, -1):
        stop = end
        while stop < len(cells) and _is_cell_line(cells[stop].text):
            stop += 1
        values = cells[end:stop]
        for start in range(top, end - 1):
            columns = [_column(c.text) for c in cells[start:end]]
            typed = sum(c.typed for c in columns)
            if typed < 2 or len(values) < len(columns):
                continue
            rows = _valid_rows(values, columns)
            used = min(rows * len(columns), len(values))  # a short last row ends the table
            if rows and (best is None or (typed, rows, len(columns)) > best[0]):
                best = ((typed, rows, len(columns)), end, columns, used)
    return None if best is None else best[1:]


def find(text: str) -> list[Span]:
    """Spans of the masked table cells, in text order: numbers at layer 2, names at layer 4."""
    norm = normalise(text)
    lines = _lines(norm)
    return sorted(
        {*_delimited(norm, lines), *_stacked(norm, lines)}, key=lambda s: (s.start, s.end)
    )
