"""Phone numbers in any format, with or without a country code.

A number is digit groups joined by a space or a hyphen; after the first, a group is two or more
digits or a bracketed number such as "(0)". It starts with "+" (needs 8 digits: "+94 77 123 4567"),
with the trunk "0" (needs 9: "077-123 4567"), or is a plain digit group followed by space-joined
groups (needs 9: "94 77 123 4567"). A date, or a date and time, is not a phone number. A bare
run of digits without "+" or "0" is left to the 8-digit catch-all.
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "PHONE"
LAYER = 2
VERIFIED = False

_PHONE = re.compile(
    r"""
    (?<![\w+])(?<!\d[.-])                        # not inside a token, a version or a date
    (?!\d{1,2}-\d{1,2}-\d{4}(?!\d))              # not a day-month-year date
    (?:
        \(?(?:\+\d+|0\d+)\)?                     # +94, (+63), 077, (011)
        (?:(?:[ -]|(?<=\)))(?:\(\d+\)|\d{2,}))*  # more groups: " 77", "-123", " (0)"
      | \d+(?:[ ]\d{2,})+                        # 94 77 123 4567
    )
    (?!\d|:\d)                                   # a time such as 14:30 is not part of the number
    """,
    re.VERBOSE,
)


def find(text: str) -> list[Span]:
    spans = []
    for m in _PHONE.finditer(normalise(text)):
        digits = sum(c.isdecimal() for c in m.group())
        if digits >= (8 if "+" in m.group() else 9):
            spans.append(Span(m.start(), m.end(), KIND, LAYER))
    return spans
