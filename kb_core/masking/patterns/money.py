"""Money: an amount with a currency, or a number next to a pay word.

* Currency before the number: LKR/Rs, BDT/Tk, BND/B$, PHP/₱, IDR/Rp, MVR/Rf, USD/$ ("Rs. 85,000/-").
* Currency code after it: "125,000 LKR" (not PHP: "100 PHP files").
* Pay word (salary, basic, allowance) then the number: "salary is 125000", "basic of 85,000.00".

The number is either written with thousands separators (1,500 / 1,25,000 / 5.000.000) or has at
least three digits, so "PHP 8.1" and "allowance of 21 days" are not money. A pay-word number
followed by a unit (days, hours, %) is not money either.
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "AMOUNT"
LAYER = 2
VERIFIED = False

_NUMBER = (
    r"(?:\d{1,3}(?:,\d{3})+"  # 1,500  125,000
    r"|\d{1,2}(?:,\d{2})+,\d{3}"  # 1,25,000  (lakh)
    r"|\d{1,3}(?:\.\d{3})+"  # 5.000.000  (Indonesian)
    r"|\d{3,})"  # 900  125000
    r"(?:[.,]\d{1,2})?"  # .50  ,50
)
_UNIT = (
    r"(?:%|(?:days?|hours?|hrs?|weeks?|months?|years?|minutes?|mins?|employees?|people|leaves?)\b)"
)
_PAY_WORD = (
    r"\b(?:salary|basic|allowances?)\b"
    r"(?:\s|[:=-]|\b(?:is|of|was|to|at|about|around|salary|pay)\b){1,8}"
    rf"{_NUMBER}(?!\d|[.,]\d|\s?{_UNIT})"
)
_CURRENCY_FIRST = (
    r"(?<![\w$₱])(?:LKR|BDT|BND|PHP|IDR|MVR|USD|Rs\.?|Tk\.?|B\$|₱|Rp\.?|Rf\.?|\$)"
    rf"\s{{0,2}}{_NUMBER}(?:/[-=])?"
)
_CURRENCY_LAST = rf"(?<![\w.,]){_NUMBER}\s?(?:LKR|BDT|BND|IDR|MVR|USD)\b"
_AMOUNT = re.compile(f"{_PAY_WORD}|{_CURRENCY_FIRST}|{_CURRENCY_LAST}", re.IGNORECASE)


def find(text: str) -> list[Span]:
    return [Span(m.start(), m.end(), KIND, LAYER) for m in _AMOUNT.finditer(normalise(text))]
