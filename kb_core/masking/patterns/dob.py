"""Dates of birth: a birth label followed by a date, e.g. "DOB: 12/05/1990", "born on 12 May 1990".

A date alone ("on 12 May 2026", "2026-10-06") is not a date of birth. The span includes the label.
Brackets and Markdown marks may stand between them ("DOB (12/05/1990)", "DOB: **12/05/1990**").
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "DOB"
LAYER = 2
VERIFIED = False

_LABEL = r"\b(?:dob|d\.o\.b|date[ ]of[ ]birth|birth[ ]?date|birthday|born)\b\.?"
_FILLER = r"(?:\s|[:=,()*_`-]|\b(?:is|was|on|the)\b){1,8}"  # brackets, Markdown marks too
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
)
_DATE = rf"""(?:
    \d{{1,2}}[/.-]\d{{1,2}}[/.-]\d{{2,4}}                              # 12/05/1990  12.05.90
  | \d{{4}}[/.-]\d{{1,2}}[/.-]\d{{1,2}}                                # 1990-05-12
  | \d{{1,2}}(?:st|nd|rd|th)?[ -]{{1,2}}(?:of[ ])?{_MONTH}[ ,-]{{1,3}}\d{{4}}   # 12 May 1990
  | {_MONTH}[ ]?\d{{1,2}}(?:st|nd|rd|th)?[ ,]{{1,3}}\d{{4}}                    # May 12, 1990
)"""
_DOB = re.compile(rf"{_LABEL}{_FILLER}{_DATE}", re.IGNORECASE | re.VERBOSE)


def find(text: str) -> list[Span]:
    return [Span(m.start(), m.end(), KIND, LAYER) for m in _DOB.finditer(normalise(text))]
