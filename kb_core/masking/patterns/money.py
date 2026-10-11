"""Money: an amount with a currency, or a number next to a pay word.

* Currency symbol (Rs, Tk, Rp, Rf, the peso sign, $ alone or after up to two letters as in US$
  A$ S$ B$) then ANY number: "Rs 50", "$5", "US$ 1,200", "Rs. 85,000/-". Rs and Tk match in any
  case ("RS 232", "TK 421"); Rf and Rp only as written, so "rf 100 mhz" is text.
* Currency code (LKR, BDT, BND, PHP, IDR, MVR, USD) then a number with thousands separators or at
  least three digits, so "PHP 8.1" is not money. A code after the number also counts ("125,000 LKR";
  not PHP, as in "100 PHP files"); so do Tk and Rs after it ("5000 Tk", "85,000 Rs.").
* Pay word (salary, basic, allowance, net pay, gross, bonus, pay, wage(s), OT/overtime amount) then
  an amount of three or more digits or with thousands separators. When only filler words
  (is, of, was ...) sit between them the span includes the pay word ("salary is 125000"); when up to
  five other words sit between them ("The salary of Nimal is 125,000") only the amount is spanned,
  so the name is left to the name layer. A word that marks a code between the two ("pay element
  1001", "salary error 404", "pay slip 12345", "salary ticket 12345") stops the match, and so
  does a count word after the number ("pay slips for 120 staff", "250 rows").

A year alone (1900 to 2099, no separators) is not an amount, but it may sit between the pay word
and the amount ("salary for March 2026 is 85,000"). A pay-word amount followed by a unit (days,
hours, %, ...) is not money either.
"""

import re

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

KIND: Kind = "AMOUNT"
LAYER = 2
VERIFIED = False

_GROUPED = (
    r"(?:\d{1,3}(?:,\d{3})+"  # 1,500  125,000
    r"|\d{1,2}(?:,\d{2})+,\d{3}"  # 1,25,000  (lakh)
    r"|\d{1,3}(?:\.\d{3})+)"  # 5.000.000  (Indonesian)
)
_DECIMALS = r"(?:[.,]\d{1,2})?"  # .50  ,50
_NUMBER = rf"(?:{_GROUPED}|\d{{3,}}){_DECIMALS}"  # grouped, or 3+ digits: 900  125000
_ANY_NUMBER = rf"(?:{_GROUPED}|\d+){_DECIMALS}"  # after a currency symbol: 5  50
_NOT_A_YEAR = r"(?!(?:19|20)\d{2}(?!\d|[.,]\d))"
_UNIT = (
    r"(?:%|(?:days?|hours?|hrs?|weeks?|months?|years?|minutes?|mins?|leaves?"
    r"|employees?|people|staff|users?|rows?|records?|items?|entries|companies|persons?)\b)"
)
# $ alone or after up to two letters (US$ A$ S$ B$); Rf and Rp only as written ("rf 100 mhz")
_SYMBOL = r"(?:Rs\.?|Tk\.?|(?-i:Rf|Rp)\.?|[A-Za-z]{0,2}\$|₱)"
_CODE = r"(?:LKR|BDT|BND|PHP|IDR|MVR|USD)"
_SUFFIX = r"(?:/[-=])?"  # "Rs. 85,000/-"  "Rs. 85,000/="

_PAY_WORD = (
    r"\b(?:salary|basic|allowances?|net[ ]pay|gross|bonus|pay|wages?|(?:ot|overtime)[ ]amount)\b"
)
_PAY_AMOUNT = rf"{_NOT_A_YEAR}{_NUMBER}(?!\d|[.,]\d|\s?{_UNIT}){_SUFFIX}"
_PAY_NEAR = (
    rf"{_PAY_WORD}(?:\s|[:=-]|\b(?:is|of|was|to|at|about|around|salary|pay)\b){{1,8}}{_PAY_AMOUNT}"
)
_CODE_WORD = (  # "pay element 1001", "salary error 404", "pay slip 12345": a code, not an amount
    r"(?:codes?|elements?|types?|groups?|grades?|scales?|runs?|periods?|ids?|nos?|numbers?|refs?"
    r"|categor(?:y|ies)|class|templates?|rules?|levels?|errors?|http|status|tickets?|cases?|issues?"
    r"|slips?|cycles?|components?|heads?|batch(?:es)?|schemes?|structures?|plans?|calendars?)"
)
_GAP_WORD = (  # a word, or a year; not a word that marks a code
    rf"(?:(?!{_CODE_WORD}\b)[^\W\d_]+(?:['\u2019][^\W\d_]+)?|(?:19|20)\d{{2}}(?!\d))"
)
_PAY_FAR = (
    rf"{_PAY_WORD}(?:[ :=,-]{{1,3}}{_GAP_WORD}){{0,5}}?[ :=,-]{{1,3}}"
    rf"(?P<amount>(?:(?:{_SYMBOL}|{_CODE})\s{{0,2}})?{_PAY_AMOUNT})"
)
_CURRENCY_FIRST = (
    rf"(?<![\w$₱])(?:{_SYMBOL}\s{{0,2}}{_ANY_NUMBER}|{_CODE}\s{{0,2}}{_NUMBER}){_SUFFIX}"
)
_CURRENCY_LAST = rf"(?<![\w.,]){_NUMBER}\s?(?:(?:LKR|BDT|BND|IDR|MVR|USD|Tk|Rs)\b\.?)"
_AMOUNT = re.compile(f"{_PAY_NEAR}|{_PAY_FAR}|{_CURRENCY_FIRST}|{_CURRENCY_LAST}", re.IGNORECASE)


def find(text: str) -> list[Span]:
    spans = []
    for m in _AMOUNT.finditer(normalise(text)):
        start, end = m.span("amount") if m.group("amount") else m.span()
        spans.append(Span(start, end, KIND, LAYER))
    return spans
