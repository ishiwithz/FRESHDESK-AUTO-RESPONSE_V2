"""ID-like codes: one token mixing letters and digits, or digit groups joined by "-" or ".".

* A token (letters, digits, underscore) with at least one letter and at least five digits:
  `A123456`, `EMP00123`, `123456789V`.
* Digit groups joined by "-" or ".", at least 7 digits in all (Brunei IC `01-234567`, SSS, TIN,
  Pag-IBIG, NPWP). A date, a year range (`2025-2026`) and a run joined only by dots (a version, an
  IP address, `5.000.000`) are not IDs.
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "NATIONAL_ID"
LAYER = 2
VERIFIED = False

_TOKEN = re.compile(r"(?<!\w)\w{6,}(?!\w)")
_GROUPS = re.compile(r"(?<!\w)(?<!\d[-.])\d+(?:[-.]\d+)+(?!\w)")
_DATE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}-\d{4}")


def _is_code(token: str) -> bool:
    return any(c.isalpha() for c in token) and sum(c.isdecimal() for c in token) >= 5


def _is_id_groups(candidate: str) -> bool:
    groups = re.split(r"[-.]", candidate)
    return (
        sum(len(g) for g in groups) >= 7
        and "-" in candidate  # dots alone: a version, an IP address or a thousands format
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
