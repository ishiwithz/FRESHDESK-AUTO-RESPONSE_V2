"""Employee numbers: 3 to 10 digits right after an employee label (owner, 2026-10-11).

Labels: Emp, Emp., Emp No, Employee, Employee No/Number(s)/ID, EPF, EPF No, Staff No/ID. After the
label may come spaces, ":", "#", "=", "-", "is" or Markdown bold "**". A range (`N to M`, `N - M`,
`N-M`) masks both numbers. Only the digits are masked; the label stays readable.
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "EMPLOYEE_ID"
LAYER = 2
VERIFIED = False

_LABEL = r"""
    \b(?:
        emp(?:loyee)?\.?(?:[ ]+(?:nos?|numbers?|id)\b\.?)?
      | epf(?:[ ]+no\b\.?)?
      | staff[ ]+(?:nos?|numbers?|id)\b\.?
    )
"""
_AFTER_LABEL = r"(?:\s|[:#=-]|\*\*|\bis\b){0,12}"
_NUMBER = r"\d{3,10}(?!\d)"
_RANGE_TO = r"(?:[ ]+to[ ]+|[ ]*-[ ]*)"  # "N to M", "N - M", "N-M"
_EMPLOYEE_NO = re.compile(
    rf"{_LABEL}{_AFTER_LABEL}(?P<first>{_NUMBER})(?:{_RANGE_TO}(?P<second>{_NUMBER}))?",
    re.IGNORECASE | re.VERBOSE,
)


def find(text: str) -> list[Span]:
    spans = []
    for m in _EMPLOYEE_NO.finditer(normalise(text)):
        for group in ("first", "second"):
            start, end = m.span(group)
            if start >= 0:
                spans.append(Span(start, end, KIND, LAYER))
    return spans
