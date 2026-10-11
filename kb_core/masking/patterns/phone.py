"""Phone numbers in any format, with or without a country code.

A number is digit groups joined by a space, a hyphen or a dot. It starts with:
* "+" (needs 8 digits): later groups may be single digits ("+94 11 2 345 678"), but a trailing
  single digit is left out ("+94 77 123 4567 5 times");
* the trunk "0" (needs 9): "077-123 4567", "077.123.4567", also right after a number and a hyphen
  ("1990-0112 345 678");
* a plain digit group followed by space- or dot-joined groups of 2+ digits (needs 9):
  "94 77 123 4567", "555.123.4567".

A dotted number is not an IP address, and unless it starts with "+" or "0" it needs three groups or
more, so "12345.6789", "2.3.1" and "192.168.100.200" stay text. A date, or a date and time, is not
a phone number. A bare run of digits without "+" or "0" is left to the 8-digit catch-all.
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "PHONE"
LAYER = 2
VERIFIED = False

_SEP = r"(?:[ ]{1,2}|[.-]|(?<=\)))"  # two spaces: an invisible mark next to a space
_PHONE = re.compile(
    rf"""
    (?<![\w+])                                      # not inside a token
    (?!\d{{1,2}}[-.]\d{{1,2}}[-.]\d{{4}}(?!\d))    # not a day-month-year date
    (?:
        (?<!\d[.-])\(?\+\d+\)?(?:{_SEP}(?:\(\d+\)|\d{{2,}}|\d(?={_SEP}\d)))*   # +94 77 123 4567
      | (?<!\d[.-])\(?0\d+\)?(?:{_SEP}(?:\(\d+\)|\d{{2,}}))*                  # 077-123 4567
      | \(?0\d+\)?(?:[ ]{{1,2}}\d{{2,}})+                          # 0112 345 678, after 1990-
      | (?<!\d[.-])\d+(?:[ .]\d{{2,}})+                              # 94 77 123 4567
    )
    (?!\d|:\d\d(?!\d))   # not a time such as 14:30
    """,
    re.VERBOSE,
)
_IP_ADDRESS = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")


def _is_phone(candidate: str) -> bool:
    if sum(c.isdecimal() for c in candidate) < (8 if "+" in candidate else 9):
        return False
    if "." not in candidate:
        return True
    groups = len(re.findall(r"\d+", candidate))
    plain = candidate.lstrip("(")[0] not in "+0"
    return (groups >= 3 or not plain) and not _IP_ADDRESS.fullmatch(candidate)


def find(text: str) -> list[Span]:
    return [
        Span(m.start(), m.end(), KIND, LAYER)
        for m in _PHONE.finditer(normalise(text))
        if _is_phone(m.group())
    ]
