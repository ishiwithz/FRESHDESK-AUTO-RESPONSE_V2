"""Tables pasted into a ticket (final review C1): cells are masked by their column header.

Payroll tickets paste rows from Excel and HR systems. Four layouts are read:
* cells joined by tabs (a line with two tabs or more, or two lines or more with tabs);
* Markdown rows, cells between "|" (a "|---|---|" line is skipped);
* space-aligned columns: two lines or more in a row, each with two or more runs of 2+ spaces;
* one cell per line under a header block, how an HTML table often reaches a plain-text body: two
  or more short header lines (no digits, at most four words), then the values row by row. Where
  the header block ends and the values begin is chosen so that the labelled columns hold the
  right sort of value (a number under "Emp No", a name under "Name").

The first row of a delimited block is its header when none of its cells holds a number. A block of
two columns whose first cells are labels ("Employee Name | Kasun ...", "Basic Salary | 85,000") is
read row by row instead, each value under its own label, unless its first row's second cell is a
label too ("Name | Amount" over a total row is a header). A cell is masked by its column header
(final re-review NB-3 keeps the product values of a table readable):
* a number with 3 digits or more (currency marks allowed) is EMPLOYEE_ID under an employee label
  (Emp No, Employee ID/Code, Staff No, EPF No, Service No, or, next to a column that names a
  person, a bare "ID", "No", "#" or "Code" or a header ending in one: "Payroll No", "Badge ID"),
  DOB under a birth label and PHONE under a phone label;
* under a count, leave or balance header (Days, Hours, Qty, Leave, Balance, OT, ...) a number stays
  (a leave balance, OT hours), unless the header also has a pay word ("Loan Balance", "OT Amount")
  or the number is grouped ("Leave Encashment | 25,000") under a header that is not a unit (Days,
  Hours, Qty, ...);
* under a pay word it is AMOUNT, a year-like value included ("Basic Salary | 2050"), and so is a
  grouped number ("85,000") or one with exactly two decimals ("85,000.00") under any other header;
* under any other header (Code, Version, IP, Start, Ticket, ...) an ungrouped number stays: error
  codes, versions, addresses and shift times are product text. With no header row at all, a
  grouped number is AMOUNT and a number of 4 digits or more is NUMBER, except a year; a 3-digit
  code stays;
* under an employee label, a one-token code with 3 digits or more ("E-1048") is EMPLOYEE_ID;
* one to four capitalised or ALL-CAPS words (an initial, a title or a particle such as "bin" or
  "dela" may come with them) under a header that names a person (Name, Employee Name, Full Name,
  Employee, Staff, Requester, Manager, ...) are a PERSON, at layer 4, so the allow-list rules for
  names apply. "Shift Name", "File Name" and the like name no person. Under a bare "Name" header a
  place, unit or leave type ("Head Office", "Colombo Branch", "Annual Leave") is no person, and a
  cell that is itself a label ("Basic Salary") is never a name.
A one-cell-per-line block is a table only when its values fit the typed columns, so a menu path
("Employee", "Salary Details", "Basic Salary", "2026") is not one. Dates, times and percentages are
not numbers here, and the headers stay as they are. This module only produces `Span`s; nothing is
logged.
"""

import re
from dataclasses import dataclass, replace
from functools import lru_cache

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
    r"\b(?:days?|hours?|hrs?|minutes?|mins?|count|qty|quantity|years?|months?|weeks?|leaves?"
    r"|balances?|ot)\b",
    re.I,
)
# A count that is never money, even when grouped ("Total Hours | 1,250"); "Leave" and "Balance"
# are not units: a grouped value under them is an amount ("Leave Encashment | 25,000").
_UNIT_LABEL = re.compile(
    r"\b(?:days?|hours?|hrs?|minutes?|mins?|count|qty|quantity|years?|months?|weeks?|units?)\b",
    re.I,
)
# A pay word that makes a count or balance header hold money ("Loan Balance", "OT Amount"); not
# "OT", "Overtime" or "Total", which also head hours and days.
_STRONG_PAY_LABEL = re.compile(
    r"\b(?:salar(?:y|ies)|basic|allowances?|net|gross|bonus(?:es)?|pay|paid|payments?|wages?"
    r"|amounts?|increments?|arrears|deductions?|loans?|advances?|reimbursements?|claims?"
    r"|incentives?|commissions?|gratuity|contributions?|earnings?|tax|apit|paye|ctc|lkr|bdt|bnd"
    r"|php|idr|mvr|usd|rs|tk)\b",
    re.IGNORECASE,
)
_BARE_NAME = re.compile(r"^names?$", re.IGNORECASE)
# "ID", "No", "#", "Code": next to a column that names a person, an employee number column
_BARE_ID = re.compile(r"^(?:id|no\.?|#|number|code|ref)$", re.IGNORECASE)
# "Payroll No", "Badge ID": next to a column that names a person, employee numbers too; not the
# numbers of a ticket, a product thing, a contact or an identity document
_ID_SUFFIX = re.compile(r"(?:^|[ ._-])(?:no\.?|number|id|\#)$", re.IGNORECASE)
_OTHER_NUMBER = re.compile(
    r"\b(?:ticket|case|request|error|version|build|line|row|page|step|item|invoice|order|serial"
    r"|ref|reference|account|acc|bank|nic|passport|national|tel|phone|mobile|contact|fax)\b",
    re.IGNORECASE,
)
# Words of a place, a unit or a product thing: under a bare "Name" header such a cell is no person.
_THING_WORDS = frozenset(
    {"office", "branch", "leave", "leaves", "shift", "department", "dept", "division", "unit",
     "section", "team", "group", "grade", "category", "type", "code", "report", "module", "screen",
     "holiday", "allowance", "deduction", "salary", "payroll", "company", "project", "site",
     "location", "region", "zone", "centre", "center", "plant", "factory", "store", "warehouse",
     "head", "main", "city", "road", "street", "bank", "account", "policy", "scheme", "plan"}
)  # fmt: skip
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
_GROUPED = re.compile(r"\d,\d{2,3}(?!\d)")
# a grouped number with exactly two decimals: money under any header ("85,000.00", "1.234.567,89")
_TWO_DECIMALS = re.compile(
    r"(?<![\d.,])(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})\.\d{2}(?![\d.,])"
    r"|(?<![\d.,])\d{1,3}(?:\.\d{3})+,\d{2}(?![\d.,])"
)
_MIN_HEADERLESS_DIGITS = 4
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
    strong_pay: bool = False
    birth: bool = False
    phone: bool = False
    count: bool = False
    unit: bool = False
    person: bool = False
    bare_name: bool = False
    bare_id: bool = False

    @property
    def typed(self) -> bool:
        return self.employee or self.pay or self.birth or self.phone or self.person


_NO_COLUMN = _Column()


@lru_cache(maxsize=4096)  # pure: a table scan asks about the same few headers again and again
def _column(header: str) -> _Column:
    label = header.strip(" :*_`#").strip()
    return _Column(
        employee=bool(_EMPLOYEE_LABEL.search(label)),
        pay=bool(_PAY_LABEL.search(label)),
        strong_pay=bool(_STRONG_PAY_LABEL.search(label)),
        birth=bool(_BIRTH_LABEL.search(label)),
        phone=bool(_PHONE_LABEL.search(label)),
        count=bool(_COUNT_LABEL.search(label)),
        unit=bool(_UNIT_LABEL.search(label)),
        person=bool(_PERSON_LABEL.match(label)),
        bare_name=bool(_BARE_NAME.match(label)),
        bare_id=bool(
            _BARE_ID.match(header.strip(" :*_`"))
            or (_ID_SUFFIX.search(label) and not _OTHER_NUMBER.search(label))
        ),
    )


def _columns(headers: list[str]) -> list[_Column]:
    """The columns of a header row; with a column that names a person, a bare "ID", "No", "#" or
    "Code" column, or one whose header ends in "No", "Number", "ID" or "#" ("Payroll No"), holds
    employee numbers."""
    columns = [_column(header) for header in headers]
    if any(column.person for column in columns):
        columns = [replace(c, employee=True) if c.bare_id else c for c in columns]
    return columns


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


def _is_label(value: str) -> bool:
    """A cell that is itself a typed header ("Basic Salary", "Emp No"), never a value."""
    return _column(value).typed


def _is_person(value: str, column: _Column) -> bool:
    if not _is_name(value) or _is_label(value):
        return False
    words = {word.casefold().strip(".,") for word in value.split()}
    return not (column.bare_name and words & _THING_WORDS)


def _kind(value: str, column: _Column, *, headed: bool = True) -> Kind | None:
    """The kind of a cell's value under this column, or None if it is not masked.

    `headed` is False for the cells of a block with no header row.
    """
    if column.person and _is_person(value, column):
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
    grouped = _GROUPED.search(value) is not None
    if column.count and not column.strong_pay and (column.unit or not grouped):
        return None
    if column.pay or grouped or _TWO_DECIMALS.search(value):
        return "AMOUNT"
    if headed or _YEAR.fullmatch(value):
        return None
    return "NUMBER" if _digits(value) >= _MIN_HEADERLESS_DIGITS else None


def _span(cell: _Cell, column: _Column, *, headed: bool = True) -> Span | None:
    kind = _kind(cell.text, column, headed=headed)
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
    return bool(texts) and all(
        (_LETTERS.search(t) or t == "#") and not _is_number(t) for t in texts
    )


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


def _is_label_cell(text: str) -> bool:
    words = text.split()
    return 0 < len(words) <= _MAX_HEADER_WORDS and not _DIGIT.search(text)


def _key_value_columns(rows: list[list[_Cell]]) -> list[_Column] | None:
    """The label of each row, when a block of two columns holds labels and their values.

    Every first cell is a label, the first row's is typed ("Employee Name"), and a later row has
    a typed label over a number ("Basic Salary | 85,000"): the first row is then no header.
    """
    if any(len(row) != 2 or not _is_label_cell(row[0].text) for row in rows):
        return None
    labels = [_column(row[0].text) for row in rows]
    if not labels[0].typed or _is_label(rows[0][1].text):  # "Name | Amount" is a header row
        return None
    later = zip(labels[1:], rows[1:], strict=True)
    if not any(label.typed and _is_number(row[1].text) for label, row in later):
        return None
    return labels


def _delimited(text: str, lines: list[tuple[int, int]]) -> list[Span]:
    spans = []
    for rows in _delimited_blocks(text, lines):
        labels = _key_value_columns(rows)
        if labels is not None:
            for label, row in zip(labels, rows, strict=True):
                if (span := _span(row[1], label)) is not None:
                    spans.append(span)
            continue
        columns: list[_Column] = []
        if _is_header(rows[0]):
            columns = _columns([c.text for c in rows[0]])
            rows = rows[1:]
        for row in rows:
            for index, cell in enumerate(row):
                column = columns[index] if index < len(columns) else _NO_COLUMN
                if cell.text and (span := _span(cell, column, headed=bool(columns))) is not None:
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
        return _is_person(value, column) or (column.employee and _kind(value, column) is not None)
    if column.employee or column.pay or column.phone:
        return _kind(value, column) is not None
    if column.birth:
        return _DATE.fullmatch(value) is not None
    return True


def _valid_rows(cells: list[_Cell], start: int, stop: int, columns: list[_Column]) -> int:
    """How many rows of cells[start:stop] from the first fit the typed columns (a short last row
    counts). Only the rows it reads are looked at, so a long run of lines costs nothing."""
    width = len(columns)
    rows = 0
    for first in range(start, stop, width):
        row = cells[first : min(first + width, stop)]
        if not all(_fits(c.text, columns[k]) for k, c in enumerate(row) if columns[k].typed):
            break
        rows += 1
    return rows


def _run_ends(cells: list[_Cell]) -> list[int]:
    """For each line, where the run of cell lines that starts there ends (one pass, from the
    back), so finding the values under a header block never rescans the text."""
    ends = [len(cells)] * (len(cells) + 1)
    for k in range(len(cells) - 1, -1, -1):
        ends[k] = ends[k + 1] if _is_cell_line(cells[k].text) else k
    return ends


def _stacked(text: str, lines: list[tuple[int, int]]) -> list[Span]:
    cells = [_cell(text, a, b) for a, b in lines]
    run_ends = _run_ends(cells)
    spans: list[Span] = []
    i = 0
    while i < len(cells):
        if not _is_header_line(cells[i].text):
            i += 1
            continue
        top = i
        while i < len(cells) and i - top < _MAX_HEADER_LINES and _is_header_line(cells[i].text):
            i += 1
        layout = _best_layout(cells, top, i, run_ends)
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
    cells: list[_Cell], top: int, bottom: int, run_ends: list[int]
) -> tuple[int, list[_Column], int] | None:
    """(first value line, columns, value lines) of the header block in [top, bottom) that fits best.

    The values may start inside the block (a name in the first column looks like a header), so
    every split is tried; the one with the most typed columns, then the most rows, wins.
    """
    best: tuple[tuple[int, int, int], int, list[_Column], int] | None = None
    for end in range(bottom, top + 1, -1):
        stop = run_ends[end]
        for start in range(top, end - 1):
            columns = _columns([c.text for c in cells[start:end]])
            typed = sum(c.typed for c in columns)
            if typed < 2 or stop - end < len(columns):
                continue
            rows = _valid_rows(cells, end, stop, columns)
            used = min(rows * len(columns), stop - end)  # a short last row ends the table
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
