"""ID-like codes: one token mixing letters and digits, or digit groups joined by "-" or ".".

* A token (letters, digits, underscore) with at least one letter and at least five digits:
  `A123456`, `EMP00123`, `123456789V`.
* Digit groups joined by "-" or ".", at least 7 digits in all (Brunei IC `01-234567`, SSS, TIN,
  Pag-IBIG, NPWP). A date, a range of two dates and a year range (`2025-2026`) are not IDs. A run
  joined only by dots is an ID only with 12 or more digits in 5 or more groups
  (`12.345.678.9.012.345`); shorter ones are versions, IP addresses, builds or amounts
  (`5.000.000`).
* A token that starts with `0x` is a hex value (`0x80070005`), not an ID.
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "NATIONAL_ID"
LAYER = 2
VERIFIED = False

_TOKEN = re.compile(r"(?<!\w)\w{6,}(?!\w)")
_GROUPS = re.compile(r"(?<!\w)(?<!\d[-.])\d+(?:[-.]\d+)+(?!\w)")
_ONE_DATE = r"(?:\d{4}[-.]\d{1,2}[-.]\d{1,2}|\d{1,2}[-.]\d{1,2}[-.]\d{4})"
_DATE = re.compile(rf"{_ONE_DATE}(?:-{_ONE_DATE})?")  # a date, or a range of two


def _is_code(token: str) -> bool:
    if token[:2].lower() == "0x":
        return False
    return any(c.isalpha() for c in token) and sum(c.isdecimal() for c in token) >= 5


def _is_id_groups(candidate: str) -> bool:
    groups = re.split(r"[-.]", candidate)
    digits = sum(len(g) for g in groups)
    if "-" not in candidate:  # dots alone: a version, IP address, build or thousands format
        return digits >= 12 and len(groups) >= 5
    return (
        digits >= 7
        and not _DATE.fullmatch(candidate)
        and (len(groups) > 2 or len(groups[0]) <= 2)  # "2025-2026", "100-2000": a range
    )


def find(text: str) -> list[Span]:
    norm = normalise(text)
    tokens = (m for m in _TOKEN.finditer(norm) if _is_code(m.group()))
    groups = (m for m in _GROUPS.finditer(norm) if _is_id_groups(m.group()))
    return sorted(
        (Span(m.start(), m.end(), KIND, LAYER) for m in (*tokens, *groups)),
        key=lambda s: (s.start, s.end),
    )
