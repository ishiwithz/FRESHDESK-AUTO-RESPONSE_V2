"""Employee numbers: 3 to 10 digits right after an employee label (owner, 2026-10-11).

Labels: Emp, Emp., Emp No, Employee, Employee No/Number(s)/ID(s)/Code(s), EPF, EPF No/Number(s),
Staff No/Number(s)/ID(s)/Code(s), Service No/Number(s). After the label may come spaces, ":", "#",
"=", "-", "is", brackets or Markdown marks ("**", "_", "`"). Several numbers may follow, joined by
",", ";", "and", "or", "&", "/", "to" or "-" (`1001, 1002 and 1003`, `204500 to 204560`,
`12345/12346`): every number in the chain is masked. Only the digits are masked; the label stays
readable. "E-1048" style codes are left to the per-client patterns (layer 3).
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "EMPLOYEE_ID"
LAYER = 2
VERIFIED = False

_LABEL = r"""
    \b(?:
        emp(?:loyee)?\.?(?:[ ]+(?:nos?|numbers?|ids?|codes?)\b\.?)?
      | epf(?:[ ]+(?:nos?|numbers?)\b\.?)?
      | staff[ ]+(?:nos?|numbers?|ids?|codes?)\b\.?
      | service[ ]+(?:nos?|numbers?)\b\.?
    )
"""
_AFTER_LABEL = r"(?:\s|[:#=()*_`-]|\bis\b){0,12}"
_NUMBER = r"\d{3,10}(?!\d)"
_JOIN = r"(?:[ ]*[,;&/-][ ]*(?:(?:and|or)[ ]+)?|[ ]+(?:and|or|to)[ ]+)"  # , ; & / - and or to
_CHAIN = re.compile(
    rf"{_LABEL}{_AFTER_LABEL}(?P<numbers>{_NUMBER}(?:{_JOIN}{_NUMBER})*)", re.I | re.X
)
_DIGITS = re.compile(r"\d+")


def find(text: str) -> list[Span]:
    norm = normalise(text)
    return [
        Span(number.start(), number.end(), KIND, LAYER)
        for chain in _CHAIN.finditer(norm)
        for number in _DIGITS.finditer(norm, *chain.span("numbers"))
    ]
