"""Money: an amount with a currency, or a number next to a pay word.

* Currency symbol (Rs, Tk, Rp, Rf, the peso sign, $ alone or after up to two letters as in US$
  A$ S$ B$) then ANY number: "Rs 50", "$5", "US$ 1,200", "Rs. 85,000/-". Rs and Tk match in any
  case ("RS 232", "TK 421"); Rf and Rp only as written, so "rf 100 mhz" is text.
* Between a number and a unit after it ("125000 employees") only a space or tab may stand, never a
  line break: "Salary: 125000" then "Employee No:" on the next line is not a count. A currency
  code after the number may sit on the next line ("85,000" then "LKR").
* Currency code (LKR, BDT, BND, PHP, IDR, MVR, USD) then a number with thousands separators or at
  least three digits, so "PHP 8.1" is not money. A code after the number also counts ("125,000 LKR";
  not PHP, as in "100 PHP files"); so do Tk and Rs after it ("5000 Tk", "85,000 Rs."), unless a
  serial-port style "-232" follows Rs ("115200 RS-232").
* Pay word (salary, basic, allowance, net pay, gross, bonus, pay, wage(s), OT/overtime amount) then
  an amount of three or more digits or with thousands separators. When only filler words
  (is, of, was ...) sit between them the span includes the pay word ("salary is 125000"); when up to
  five other words sit between them ("The salary of Nimal is 125,000") only the amount is spanned,
  so the name is left to the name layer.
* Code words between the pay word ("pay element 1001", "salary error 404", "pay slip 12345",
  "salary ticket 12345") stop the match for a bare digit run, but not for an amount written with
  thousands separators or decimals ("Salary slip shows 85,000"). A count word after the number
  ("pay slips for 120 staff", "250 rows") stops it too.
* After a pay-word amount, a further grouped or decimal amount within five words is masked as well
  ("My salary slip shows 85,000.00 but should be 90,000.00").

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
_FORMATTED = rf"(?:{_GROUPED}{_DECIMALS}|\d{{3,}}[.,]\d{{1,2}})"  # 85,000  85,000.00  85000.00
_NOT_A_YEAR = r"(?!(?:19|20)\d{2}(?!\d|[.,]\d))"
_UNIT = (  # a count of things is plural: "125000 Employee No" is an amount and a label
    r"(?:%|(?:days?|hours?|hrs?|weeks?|months?|years?|minutes?|mins?|leaves"
    r"|employees|people|staff|users|rows|records|items|entries|companies|persons)\b)"
)
# $ alone or after up to two letters (US$ A$ S$ B$); Rf and Rp only as written ("rf 100 mhz")
_SYMBOL = r"(?:Rs\.?|Tk\.?|(?-i:Rf|Rp)\.?|[A-Za-z]{0,2}\$|₱)"
_CODE = r"(?:LKR|BDT|BND|PHP|IDR|MVR|USD)"
_SUFFIX = r"(?:/[-=])?"  # "Rs. 85,000/-"  "Rs. 85,000/="
_CURRENCY_PREFIX = rf"(?:(?:{_SYMBOL}|{_CODE})\s{{0,2}})?"

_PAY_WORD = (
    r"\b(?:salary|basic|allowances?|net[ ]pay|gross|bonus|pay|wages?|(?:ot|overtime)[ ]amount)\b"
)


def _pay_amount(number: str) -> str:
    """`number` that is not a year and is not followed by a unit or more digits."""
    return rf"{_NOT_A_YEAR}{number}(?!\d|[.,]\d{{1,2}}(?!\d)|[ \t]?{_UNIT}){_SUFFIX}"


_CODE_WORD = (  # "pay element 1001", "salary error 404", "pay slip 12345": a code, not an amount
    r"(?:codes?|elements?|types?|groups?|grades?|scales?|runs?|periods?|ids?|nos?|numbers?|refs?"
    r"|categor(?:y|ies)|class|templates?|rules?|levels?|errors?|http|status|tickets?|cases?|issues?"
    r"|slips?|cycles?|components?|heads?|batch(?:es)?|schemes?|structures?|plans?|calendars?)"
)
_ANY_WORD = r"(?:[^\W\d_]+(?:['\u2019][^\W\d_]+)?|(?:19|20)\d{2}(?!\d))"  # a word, or a year
_GAP = r"(?:[ :=,-]{1,3}" + _ANY_WORD + r"){0,5}?[ :=,-]{1,3}"  # up to five words, then a separator
_GAP_NO_CODE_WORD = (
    rf"(?:[ :=,-]{{1,3}}(?!{_CODE_WORD}\b){_ANY_WORD}){{0,5}}?[ :=,-]{{1,3}}"  # same, no code word
)
_PAY_NEAR = (
    rf"(?P<near>{_PAY_WORD}(?:\s|[:=-]|\b(?:is|of|was|to|at|about|around|salary|pay)\b){{1,8}}"
    rf"{_pay_amount(_NUMBER)})"
)
_FAR_AMOUNT = rf"{_CURRENCY_PREFIX}{_pay_amount(_NUMBER)}"
_FORMATTED_AMOUNT = rf"{_CURRENCY_PREFIX}{_pay_amount(_FORMATTED)}"
_PAY_FAR = rf"{_PAY_WORD}{_GAP_NO_CODE_WORD}(?P<far>{_FAR_AMOUNT})"
_PAY_FAR_FORMATTED = rf"{_PAY_WORD}{_GAP}(?P<formatted>{_FORMATTED_AMOUNT})"
_NEXT_AMOUNT = re.compile(rf"{_GAP}(?P<next>{_FORMATTED_AMOUNT})", re.IGNORECASE)
_CURRENCY_FIRST = (
    rf"(?<![\w$₱])(?:{_SYMBOL}\s{{0,2}}{_ANY_NUMBER}|{_CODE}\s{{0,2}}{_NUMBER}){_SUFFIX}"
)
# "125,000 LKR", "5000 Tk", "85,000 Rs." (only Rs keeps its dot); not "115200 RS-232"
_CURRENCY_LAST = rf"(?<!\d){_NUMBER}\s?(?:(?:LKR|BDT|BND|IDR|MVR|USD|Tk)\b|Rs\b(?!-?\d)\.?)"
_AMOUNT = re.compile(
    f"{_PAY_NEAR}|{_PAY_FAR}|{_PAY_FAR_FORMATTED}|{_CURRENCY_FIRST}|{_CURRENCY_LAST}",
    re.IGNORECASE,
)


_TRAILING_CODE = re.compile(r"\s?(?:LKR|BDT|BND|IDR|MVR|USD|Tk|Rs)\.?$", re.IGNORECASE)


def find(text: str) -> list[Span]:
    """Amount spans in text order. Two of them may overlap by a currency word: the Rs in
    "204560 Rs 85,000" ends the first and starts the second."""
    norm = normalise(text)
    spans = []
    pos = 0
    while m := _AMOUNT.search(norm, pos):
        start, end = m.span(m.lastgroup or 0)  # the amount group of a pay-word match, else all
        spans.append(Span(start, end, KIND, LAYER))
        pos = max(end, m.end())
        trailing = (
            _TRAILING_CODE.search(norm, m.start(), m.end()) if norm[m.start()].isdigit() else None
        )
        if m.lastgroup is None and trailing:  # "5000 Tk": the code may begin the next amount
            pos = trailing.start()
        while m.lastgroup and (more := _NEXT_AMOUNT.match(norm, pos)):
            spans.append(Span(*more.span("next"), KIND, LAYER))
            pos = more.end()
    return spans
