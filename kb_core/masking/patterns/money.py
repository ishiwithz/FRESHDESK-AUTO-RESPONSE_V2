"""Money: an amount with a currency, or a number next to a pay word.

Only the amount is replaced, with its currency when one is written next to it ("Rs 85,000"); the
pay word stays readable ("Basic <AMOUNT_1> + Fixed Allowance <AMOUNT_2>"), because telling basic,
allowance, gross and net pay apart is the point of most payroll questions.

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
* Pay word (salary, basic, allowance, net pay, gross, bonus, pay, paid, payment, wage(s), amount,
  increment, arrears, deduction(s), loan, advance, reimbursement, claim, incentive, commission,
  gratuity, contribution, OT/overtime amount) then an amount of three or more digits, with
  thousands separators, or in thousands ("45k", "85K"). Spaces, tabs, ":", "=", "-", brackets,
  Markdown marks ("**", "_", "`"), a bracketed currency ("Salary(LKR) 85,000") and filler words
  (is, of, was ...) may sit between them; up to five other words may too ("The salary of Nimal is
  125,000"). The pay word reaches over one line break (and at most one blank line) when only such
  filler stands after it on its line: "Basic Salary" over "85000", "Basic Salary:" over
  "85,000", how a PDF payslip or a two-column HTML table pastes (final re-review NB-2). In a
  pasted table the column header still decides the kind of a cell (the masker). With other words
  after the pay word on its line, only a formatted amount, or an amount after "from", counts on
  the next line ("Net pay for March" over "85,000", "Salary was changed" over "from 85000 to
  80000"), so "Salary processing fails" over "500 Internal Server Error" stays text.
* Code words between the pay word ("pay element 1001", "salary error 404", "pay slip 12345",
  "salary ticket 12345") stop the match for a bare digit run, but not for an amount written with
  thousands separators or decimals ("Salary slip shows 85,000"). A count word after the number
  ("pay slips for 120 staff", "250 rows") stops it too.
* After a pay-word amount, a further grouped or decimal amount within five words is masked as well
  ("My salary slip shows 85,000.00 but should be 90,000.00"), and so is any amount after "to"
  ("reduced from 85000 to 80000").
* A grouped number with exactly two decimals ("85,000.00", "1,25,000.00", "1.234.567,89") is an
  amount anywhere.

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
_THOUSANDS = r"\d{1,3}(?:[.,]\d{1,2})?[ ]?[kK](?!\w)"  # 45k  85K  1.5k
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
    r"\b(?:salar(?:y|ies)|basic|allowances?|net[ ]pay|gross|bonus(?:es)?|pay|paid|payments?"
    r"|wages?|amounts?|increments?|arrears|deductions?|loans?|advances?|reimbursements?|claims?"
    r"|incentives?|commissions?|gratuity|contributions?|(?:ot|overtime)[ ]amount)\b"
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
_SEP = r"[ \t:=,()*_`-]{1,3}"  # what may stand between words: never a line break
_GAP = rf"(?:{_SEP}{_ANY_WORD}){{0,5}}?{_SEP}"  # up to five words, then a separator
_GAP_NO_CODE_WORD = rf"(?:{_SEP}(?!{_CODE_WORD}\b){_ANY_WORD}){{0,5}}?{_SEP}"  # no code word
# What may stand between a pay word and its amount on one line: blanks, punctuation, a bracketed
# currency and filler words.
_NEAR_FILL = (
    rf"(?:\((?:{_CODE}|{_SYMBOL})\)|[ \t]|[:=()*_`-]"
    r"|\b(?:is|of|was|to|at|about|around|salary|pay)\b)"
)
# The end of the pay word's line, and at most one blank line: the value is on the next line.
_LINE_BREAK = r"[ \t]*\r?\n(?:[ \t]*\r?\n)?[ \t]*"
_PAY_AMOUNT = rf"{_CURRENCY_PREFIX}(?:{_THOUSANDS}|{_pay_amount(_NUMBER)})"
# "Basic Salary: 85,000", or the label alone on its line over its value ("Basic Salary\n85000")
_PAY_NEAR = (
    rf"{_PAY_WORD}(?:{_NEAR_FILL}{{1,8}}|{_NEAR_FILL}{{0,8}}{_LINE_BREAK})(?P<near>{_PAY_AMOUNT})"
)
_FORMATTED_AMOUNT = rf"{_CURRENCY_PREFIX}{_pay_amount(_FORMATTED)}"
_PAY_FAR = rf"{_PAY_WORD}{_GAP_NO_CODE_WORD}(?P<far>{_PAY_AMOUNT})"
_PAY_FAR_FORMATTED = rf"{_PAY_WORD}{_GAP}(?P<formatted>{_FORMATTED_AMOUNT})"
# Other words after the pay word end its line: only a formatted amount, or one after "from", on
# the next line ("Net pay for March\n85,000", "Salary was changed\nfrom 85000 to 80000").
_PAY_BELOW = (
    rf"{_PAY_WORD}(?:{_SEP}{_ANY_WORD}){{1,5}}?[ \t:=,()*_`-]{{0,3}}{_LINE_BREAK}"
    rf"(?:from[ \t]+(?P<below_from>{_PAY_AMOUNT})|(?P<below>{_FORMATTED_AMOUNT}))"
)
_NEXT_AMOUNT = re.compile(rf"{_GAP}(?P<next>{_FORMATTED_AMOUNT})", re.IGNORECASE)
_TO_AMOUNT = re.compile(rf"[ \t]+to[ \t]+(?P<next>{_PAY_AMOUNT})", re.IGNORECASE)
_CURRENCY_FIRST = (
    rf"(?<![\w$₱])(?:{_SYMBOL}\s{{0,2}}{_ANY_NUMBER}|{_CODE}\s{{0,2}}{_NUMBER}){_SUFFIX}"
)
# "125,000 LKR", "5000 Tk", "85,000 Rs." (only Rs keeps its dot); not "115200 RS-232", but a
# grouped amount stays money whatever follows Rs ("85,000 Rs-0112 345 678")
_CURRENCY_LAST = (
    rf"(?<!\d)(?:{_NUMBER}\s?(?:(?:LKR|BDT|BND|IDR|MVR|USD|Tk)\b|Rs\b(?!-?\d)\.?)"
    rf"|{_GROUPED}{_DECIMALS}\s?Rs\b\.?)"
)
# "85,000.00", "1,25,000.00", "1.234.567,89": money wherever it stands (not an IP address)
_TWO_DECIMALS = (
    r"(?<![\w.,])(?:(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})\.\d{2}"
    r"|\d{1,3}(?:\.\d{3})+,\d{2})(?![\d]|[.,]\d)"
)
_AMOUNT = re.compile(
    f"{_PAY_NEAR}|{_PAY_FAR}|{_PAY_FAR_FORMATTED}|{_PAY_BELOW}"
    f"|{_CURRENCY_FIRST}|{_CURRENCY_LAST}|{_TWO_DECIMALS}",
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
        while m.lastgroup and (
            more := _NEXT_AMOUNT.match(norm, pos) or _TO_AMOUNT.match(norm, pos)
        ):
            spans.append(Span(*more.span("next"), KIND, LAYER))
            pos = more.end()
    return spans
