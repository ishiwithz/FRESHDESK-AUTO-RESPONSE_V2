"""Common patterns (layer 2) and the 8-digit catch-all (layer 5). Synthetic values only.

Every value sits in a sentence ("Please check {v} today."). A must-mask value has to be covered
by a span from the module for its kind; a near-miss must produce no span from any module.
"""

import re
import time

import pytest

from kb_core.masking import patterns
from kb_core.masking.engine import Span
from kb_core.masking.patterns import (
    _text,
    dob,
    email,
    employee_no,
    id_code,
    long_number,
    money,
    phone,
)

MUST_MASK = {
    "EMAIL": ["nimal.perera@example.com", "A.B-c+tag@sub.example.co.uk"],
    "PHONE": [
        "+94 77 123 4567",
        "+94771234567",
        "077-123 4567",
        "077\u2013123 4567",
        "(+63) 917 123 4567",
        "+880 1712-345678",
        "0112 345 678",
        "+673 712 3456",
        "+62 812-3456-7890",
        "+960 7771234",
    ],
    "NATIONAL_ID": [
        "A123456",
        "123456789V",
        "987654321x",
        "EMP00123",
        "01-234567",
        "12-3456789-0",
        "123-456-789-000",
        "1234-5678-9012",
        "12.345.678.9-012.345",
    ],
    "AMOUNT": [
        "LKR 125,000.00",
        "Rs. 85,000",
        "Rs 1,500",
        "Tk 50,000",
        "B$ 2,500",
        "₱25,000",
        "PHP 25,000",
        "Rp 5.000.000",
        "IDR 5,000,000",
        "MVR 12,000",
        "Rf 900",
        "USD 1,200.50",
        "$1,200",
        "salary is 125000",
        "basic of 85,000.00",
        "allowance 7,500",
    ],
    "DOB": [
        "DOB: 12/05/1990",
        "date of birth 1990-05-12",
        "born on 12 May 1990",
        "Birthday: May 12, 1990",
    ],
    "NUMBER": ["123456789012", "9876543210123456"],
    "EMPLOYEE_ID": [
        "Emp 204560",
        "Emp **204560**",
        "Employee No: 4521",
        "EPF 12345",
        "Emp. No 0042",
        "employee ID 98765",
        "Employee numbers 204500 to 204560",
    ],
}

NEAR_MISS = [
    "version 2.3.1",
    "V 1.0.4",
    "section 8.1.2",
    "page 12 of 40",
    "2026-10-06",
    "06/10/2026",
    "on 12 May 2026",
    "10:30",
    "14:45:00",
    "ticket #12345",
    "ticket 1234567",
    "HBS-HRM-ABS-UGD",
    "PAY-PHIL",
    "50 days",
    "2 hours",
    "3 employees",
    "100%",
    "FY2026",
    "HTTP 404",
    "error 500",
    "Windows 11",
    "Rs",
    "salary slip",
    "the basic rules",
    "50 employees joined",
    "Employee Self Service",
    "employee 3 of 10",
]

# Edges the pattern rules pin beyond the owner's list: versions, years, dates with a time,
# a programming language that shares a currency code, and pay words next to a unit.
EDGE_NEAR_MISS = [
    "Chrome 118.0.5993.118",
    "build 10.0.19045.3693",
    "IP 192.168.100.200",
    "FY 2025-2026",
    "pages 100-2000",
    "created 05-10-2026 14:30",
    "created 2026-10-06 08:30:00",
    "from 2026-10-06 2026-10-07",
    "from 01-10-2026 31-10-2026",
    "06-10-2026",
    "PHP 8.1",
    "PHP 7.4.33",
    "allowance of 21 days",
    "allowance 100 days",
    "allowance 1000 hours",
    "basic 100%",
    "salary for 2026",
    "Employee 12",
    "EPF 8 percent",
    "Staff meeting 2026",
    "Employees 3000 joined",
    "3 employees and 2 managers",
    "V 10.4.12",
    "total 12345.6789",
    "on 15.10.2026",
    "at 05.10.2026 14:30",
    "pay 3 employees",
    "pay 300 employees",
    "basic rules for 2026",
    "wages for 2025",
    "pay run for 1999",
    "bonus 12 days",
    "code 4 of 7",
    "Pay element 1001 is missing",
    "the pay run 202610 failed",
    "Allowance code 200 is missing",
    "bonus type 100 is missing",
    "gross to net grade 300 fails",
    "leave 01.10.2026-05.10.2026",
    "leave 2026-10-06-2026-10-07",
    "error 0x80070005",
    "error 0X1F2E3D4C5B",
    "address 0x1234567890AB",
    "Salary page gives error 404",
    "Pay slip fails with HTTP 500",
    "The basic salary page shows error 500",
    "Bonus upload fails with error 1001",
    "salary ticket 12345",
    "about the salary issue in ticket 4567",
    "Pay slips emailed to 120 staff",
    "Salary processing for 120 staff is stuck",
    "Allowance report exports 250 rows",
    "The wage report exported 300 records",
    "Pay slip 12345",
    "Pay component 1001",
    "Pay cycle 202610",
    "Pay head 105",
    "Pay batch 77777",
    "Pay scheme 101",
    "Bonus scheme 305",
    "Allowance head 105",
    "Gross salary report for 150 users",
    "baud 115200 RS-232",
    "rf 100 mhz",
    "rp 200 ohms",
    "advance 3 days",
    "claim type 105",
    "loan scheme 101",
    "amount of 3 employees",
    "paid 120 staff",
    "Windows 10k",
    "IP 192.168.100.20",
    "paid on 2026-10-06",
    "payment for 2026",
    "Tel: 1234",
    "phone 3 times",
    "Mobile app 2.0.1",
    "Phone 2026-10-06",
    "Phone call at 14:30",
]

# The same kinds of value written the way mail clients write them: no-break and other Unicode
# spaces, en and em dashes, a line break between the label and the number.
TYPOGRAPHY = [
    ("PHONE", "+94\u00a077\u00a0123\u00a04567"),
    ("PHONE", "077\u2013123\u00a04567"),
    ("PHONE", "077\u2014123 4567"),
    ("PHONE", "+94\u202f77\u2009123\u20074567"),
    ("PHONE", "+94\u200b77\u200b1234567"),
    ("PHONE", "077\u200e 123 4567"),
    ("PHONE", "+94\u200f 77 123 4567"),
    ("PHONE", "+94\u202b77\u202c1234567"),
    ("PHONE", "077\u00ad123 4567"),
    ("PHONE", "077\uff0d123 4567"),
    ("AMOUNT", "Rs.\u00a085,000"),
    ("AMOUNT", "LKR\u202f125,000.00"),
    ("AMOUNT", "salary\u00a0is\u00a0125000"),
    ("NATIONAL_ID", "12\u20133456789\u20130"),
    ("NATIONAL_ID", "123\u2212456\u2212789\u2212000"),
    ("DOB", "DOB:\u00a012/05/1990"),
    ("DOB", "born\u00a0on\u00a012\u00a0May\u00a01990"),
    ("DOB", "date of birth 12\u201305\u20131990"),
    ("EMPLOYEE_ID", "Emp\u00a0204560"),
    ("EMPLOYEE_ID", "Employee numbers 204500\u2013204560"),
    ("EMPLOYEE_ID", "Employee No:\r\n4521"),
    ("EMPLOYEE_ID", "Emp.\u00a0No\u00a0\u00a0\u00a00042"),
]

# More must-mask shapes the pattern rules promise.
MORE_MUST_MASK = [
    ("PHONE", "0771234567"),
    ("PHONE", "077 123 4567"),
    ("PHONE", "(011) 234 5678"),
    ("PHONE", "94 77 123 4567"),
    ("PHONE", "1 555 123 4567"),
    ("PHONE", "+1 (555) 123-4567"),
    ("PHONE", "+94 (0) 77 123 4567"),
    ("PHONE", "077.123.4567"),
    ("PHONE", "+94.77.123.4567"),
    ("PHONE", "555.123.4567"),
    ("PHONE", "94.77.123.4567"),
    ("PHONE", "+94 11 2 345 678"),
    ("PHONE", "011.2345678"),
    ("PHONE", "+94.112345678"),
    ("AMOUNT", "Rs. 85,000/-"),
    ("AMOUNT", "Rs. 85,000/="),
    ("AMOUNT", "Rs.85,000"),
    ("AMOUNT", "BDT 1,25,000"),
    ("AMOUNT", "Rp 5.000.000,50"),
    ("AMOUNT", "125,000 LKR"),
    ("AMOUNT", "rs 85000"),
    ("AMOUNT", "salary: 85,000"),
    ("AMOUNT", "basic salary 85,000"),
    ("AMOUNT", "allowances of 7,500.50"),
    ("AMOUNT", "US$ 1,200"),
    ("AMOUNT", "US$5"),
    ("AMOUNT", "A$ 5,000"),
    ("AMOUNT", "S$ 12"),
    ("AMOUNT", "RS 232"),
    ("AMOUNT", "TK 421"),
    ("AMOUNT", "Rf 40"),
    ("AMOUNT", "5000 Tk"),
    ("AMOUNT", "5000 TK"),
    ("AMOUNT", "85,000 Rs."),
    ("AMOUNT", "85,000 rs"),
    ("AMOUNT", "Rs 50"),
    ("AMOUNT", "Rs. 5"),
    ("AMOUNT", "$5"),
    ("AMOUNT", "B$ 7"),
    ("AMOUNT", "Tk 20"),
    ("AMOUNT", "Rp 500"),
    ("AMOUNT", "Rf 40.50"),
    ("AMOUNT", "net pay 98,500.00"),
    ("AMOUNT", "bonus was 15000"),
    ("AMOUNT", "wage 12,000"),
    ("AMOUNT", "wages: 90,000"),
    ("AMOUNT", "gross 150000"),
    ("AMOUNT", "pay 85000"),
    ("AMOUNT", "OT amount 4,500"),
    ("AMOUNT", "overtime amount 4500"),
    ("NATIONAL_ID", "94-77-123-4567"),
    ("NATIONAL_ID", "PO12345"),
    ("NATIONAL_ID", "ID_123456"),
    ("NATIONAL_ID", "12.345.678.9.012.345"),
    ("DOB", "D.O.B. 12.05.1990"),
    ("DOB", "Date of Birth - 12-May-1990"),
    ("DOB", "birthdate: 12th of May, 1990"),
    ("DOB", "born 1990/05/12"),
    ("DOB", "date of birth is 12/05/90"),
    ("EMPLOYEE_ID", "Employee 4521"),
    ("EMPLOYEE_ID", "Staff No 777"),
    ("EMPLOYEE_ID", "Staff ID: 0004521"),
    ("EMPLOYEE_ID", "EPF No. 1234567"),
    ("EMPLOYEE_ID", "Emp #204560"),
    ("EMPLOYEE_ID", "Employee ID is 98765"),
    ("EMPLOYEE_ID", "Employee number - 204500 - 204560"),
    ("EMPLOYEE_ID", "emp. no 1234"),
    ("EMPLOYEE_ID", "Employee numbers 1001, 1002 and 1003"),
    ("EMPLOYEE_ID", "EPF number 12345"),
    ("EMPLOYEE_ID", "EPF Nos 12345"),
    ("EMPLOYEE_ID", "EPF numbers 12345, 12346"),
    ("EMPLOYEE_ID", "Employee IDs: 1001, 1002, 1003"),
    ("EMPLOYEE_ID", "Staff IDs 3001, 3002"),
    ("EMPLOYEE_ID", "Emp IDs 1001, 1002"),
    ("EMPLOYEE_ID", "Employee Numbers: 1001; 1002; 1003"),
    ("EMPLOYEE_ID", "Emp 1001 or 1002"),
    ("EMPLOYEE_ID", "Emp 1001, 1002 or 1003"),
    ("EMPLOYEE_ID", "Employee numbers 1001, 1002, and 1003"),
    ("EMPLOYEE_ID", "Emp 2045 & 2046"),
    ("EMPLOYEE_ID", "EPF 12345/12346"),
    ("EMPLOYEE_ID", "Employee 4521 and 4522"),
    ("EMPLOYEE_ID", "Emp 1001, 1003-1005 and 1007"),
    ("EMPLOYEE_ID", "Staff ID 3001 / 3002 / 3003"),
    ("PHONE", "Tel: 712 3456"),
    ("PHONE", "Mobile 7771234"),
    ("PHONE", "call me on 7123456"),
    ("PHONE", "Contact No: 777 1234"),
    ("PHONE", "Mob. 712-3456"),
    ("PHONE", "Phone number: 7123456"),
    ("PHONE", "Telephone (01) 234 567"),
    ("EMPLOYEE_ID", "Employee Code: 1045"),
    ("EMPLOYEE_ID", "Emp Code 1046"),
    ("EMPLOYEE_ID", "Staff Code 1050"),
    ("EMPLOYEE_ID", "Service No 1051"),
    ("EMPLOYEE_ID", "employee code is 1052"),
    ("EMPLOYEE_ID", "Service Number: 1053"),
    ("EMPLOYEE_ID", "Emp Codes 1001, 1002"),
    ("EMPLOYEE_ID", "Staff Codes: 3001 and 3002"),
    ("EMPLOYEE_ID", "Emp No (1047)"),
    ("AMOUNT", "Increment of 7,500"),
    ("AMOUNT", "Arrears 12,345.67"),
    ("AMOUNT", "amount: 85000"),
    ("AMOUNT", "Loan deduction 4,500"),
    ("AMOUNT", "reimbursement claim 3,200"),
    ("AMOUNT", "commission 15000"),
    ("AMOUNT", "gratuity 250000"),
    ("AMOUNT", "incentive 12,000"),
    ("AMOUNT", "contribution 6,800"),
    ("AMOUNT", "advance 20000"),
    ("AMOUNT", "payment 45,000"),
    ("AMOUNT", "paid 45000"),
    ("AMOUNT", "deductions 3,500"),
    ("AMOUNT", "loan of 150000"),
    ("AMOUNT", "claims 2,000"),
    ("AMOUNT", "paid 45k"),
    ("AMOUNT", "Salary 85K"),
    ("AMOUNT", "bonus 1.5k"),
    ("AMOUNT", "Salary(LKR) 85,000"),
    ("AMOUNT", "Basic Salary: **85,000**"),
    ("AMOUNT", "salary *85000*"),
    ("AMOUNT", "salary `85000`"),
    ("AMOUNT", "salary __85000__"),
    ("AMOUNT", "gross of **100,000**"),
    ("AMOUNT", "Total 85,000.00"),
    ("AMOUNT", "1,25,000.00"),
    ("AMOUNT", "1.234.567,89"),
    ("DOB", "DOB: **12/05/1990**"),
    ("DOB", "DOB (12/05/1990)"),
    ("DOB", "DOB: `12/05/1990`"),
    ("DOB", "date of birth _12/05/1990_"),
    ("NUMBER", "12345678"),
    ("NUMBER", "94771234567"),
]

MODULES = {
    "EMAIL": email,
    "PHONE": phone,
    "NATIONAL_ID": id_code,
    "EMPLOYEE_ID": employee_no,
    "AMOUNT": money,
    "DOB": dob,
    "NUMBER": long_number,
}
ALL_MODULES = (*patterns.COMMON, patterns.CATCH_ALL)

POSITIVES = [(kind, value) for kind, values in MUST_MASK.items() for value in values]


def sentence(value: str) -> str:
    return f"Please check {value} today."


def find_all(text: str) -> list[Span]:
    return [span for module in ALL_MODULES for span in module.find(text)]


def covered(spans: list[Span], start: int, end: int) -> bool:
    return any(s.start <= start and end <= s.end for s in spans)


_CURRENCY_START = re.compile(
    r"(?:Rs|Tk|Rp|Rf|LKR|BDT|BND|PHP|IDR|MVR|USD|[A-Za-z]{0,2}\$)(?![A-Za-z])", re.IGNORECASE
)


def assert_masks(kind: str, value: str) -> None:
    """The module for `kind` covers `value`.

    Employee numbers: exactly the digits. Amounts: every digit, but never a pay word in front.
    """
    module = MODULES[kind]
    text = sentence(value)
    spans = module.find(text)
    assert all(s.kind == kind and s.layer == module.LAYER for s in spans)
    start = text.index(value)
    if kind == "EMPLOYEE_ID":
        digits = [m.group() for m in re.finditer(r"\d+", value)]
        assert [text[s.start : s.end] for s in spans] == digits
    elif kind in {"AMOUNT", "DOB"} or (kind == "PHONE" and value[0].isalpha()):
        # every digit; closing Markdown marks and a phone label may stay outside
        digits = [start + i for i, c in enumerate(value) if c.isdigit()]
        assert all(any(s.start <= i < s.end for s in spans) for i in digits), (value, spans)
        pay_word = value[0].isalpha() and not _CURRENCY_START.match(value)
        if kind == "AMOUNT" and pay_word:  # the pay word stays readable
            assert not any(s.start <= start < s.end for s in spans), (value, spans)
    else:
        assert covered(spans, start, start + len(value)), (kind, value, spans)


@pytest.mark.parametrize(("kind", "value"), POSITIVES, ids=[f"{k}:{v}" for k, v in POSITIVES])
def test_value_is_covered_by_its_module(kind: str, value: str) -> None:
    assert_masks(kind, value)


@pytest.mark.parametrize(
    ("kind", "value"), MORE_MUST_MASK, ids=[f"{k}:{v}" for k, v in MORE_MUST_MASK]
)
def test_more_shapes_are_covered(kind: str, value: str) -> None:
    assert_masks(kind, value)


@pytest.mark.parametrize(("kind", "value"), TYPOGRAPHY, ids=[f"{k}:{v!r}" for k, v in TYPOGRAPHY])
def test_typography_from_mail_clients(kind: str, value: str) -> None:
    assert_masks(kind, value)


@pytest.mark.parametrize("value", [*NEAR_MISS, *EDGE_NEAR_MISS])
def test_near_miss_gets_no_span_from_any_module(value: str) -> None:
    text = sentence(value)
    assert find_all(text) == [], text


def test_the_must_mask_and_near_miss_lists_do_not_overlap() -> None:
    values = {v for vs in MUST_MASK.values() for v in vs}
    assert values.isdisjoint(NEAR_MISS) and values.isdisjoint(EDGE_NEAR_MISS)


def test_every_pattern_is_unverified() -> None:
    assert all(m.VERIFIED is False for m in (*patterns.COMMON, patterns.CATCH_ALL))


def test_modules_declare_kind_and_layer() -> None:
    assert (email, phone, id_code, employee_no, money, dob) == patterns.COMMON
    assert patterns.CATCH_ALL is long_number
    expected = {
        email: "EMAIL",
        phone: "PHONE",
        id_code: "NATIONAL_ID",
        employee_no: "EMPLOYEE_ID",
        money: "AMOUNT",
        dob: "DOB",
        long_number: "NUMBER",
    }
    for module, kind in expected.items():
        layer = 5 if module is long_number else 2
        assert (kind, layer) == (module.KIND, module.LAYER)


def test_crlf_inside_text() -> None:
    text = "Phone:\r\n+94 77 123 4567\r\nRs. 85,000"
    assert covered(phone.find(text), text.index("+94"), text.index("4567") + 4)
    assert covered(money.find(text), text.index("Rs."), len(text))


def test_spans_index_the_original_text_not_a_normalised_copy() -> None:
    text = "Call\u00a0+94\u00a077\u00a0123\u00a04567\u2014thanks"
    (span,) = phone.find(text)
    assert text[span.start : span.end] == "+94\u00a077\u00a0123\u00a04567"


def test_employee_label_stays_and_both_range_ends_are_masked() -> None:
    text = "Employee numbers 204500 to 204560 were moved."
    spans = employee_no.find(text)
    assert [text[s.start : s.end] for s in spans] == ["204500", "204560"]
    text = "Emp **204560**"
    (span,) = employee_no.find(text)
    assert text[span.start : span.end] == "204560"


def test_a_phone_is_not_stretched_over_a_following_time() -> None:
    text = "Call 0771234567 14:30 please"
    (span,) = phone.find(text)
    assert text[span.start : span.end] == "0771234567"


def test_a_phone_after_a_dot_is_found_but_a_version_is_not() -> None:
    text = "Tel.077 123 4567 or v1.0771234567"
    spans = phone.find(text)
    assert [text[s.start : s.end] for s in spans] == ["077 123 4567"]


def test_two_phones_in_a_row_are_both_covered() -> None:
    text = "Numbers: 0771234567 0112345678."
    spans = phone.find(text)
    for number in ("0771234567", "0112345678"):
        assert covered(spans, text.index(number), text.index(number) + len(number))


def test_a_date_before_a_time_is_not_a_phone() -> None:
    assert phone.find("Opened 05-10-2026 14:30 by the user") == []


def test_label_before_a_dashed_id_is_not_swallowed() -> None:
    text = "TIN-123-456-789-000 was typed."
    (span,) = id_code.find(text)
    assert text[span.start : span.end] == "123-456-789-000"


def test_email_stops_before_closing_punctuation() -> None:
    text = "Write to <nimal@example.com>, or to nimal@example.com."
    spans = email.find(text)
    assert [text[s.start : s.end] for s in spans] == ["nimal@example.com"] * 2


def test_an_amount_span_holds_the_amount_and_its_currency_never_the_pay_word() -> None:
    text = "Her salary is 125000 and her allowance is Rs. 7,500/- per month."
    assert [text[s.start : s.end] for s in money.find(text)] == ["125000", "Rs. 7,500/-"]


def test_empty_and_plain_text_have_no_spans() -> None:
    for module in ALL_MODULES:
        assert module.find("") == []
        assert module.find("Hello, how do I reset my password?") == []


HOSTILE = [
    "9" * 30000,
    "0" * 30000,
    "00 " * 10000,
    "1 " * 15000,
    "+" + "1 " * 10000,
    "1-" * 15000,
    "1." * 15000,
    "0-" * 15000,
    "x@" * 15000,
    "a." * 15000,
    "a" * 30000,
    "Emp" + " " * 30000 + "x",
    "Emp " * 7000,
    "Emp 123, " * 6000,
    "Emp 123/" * 6000,
    "salary a " * 5000,
    "pay of the " * 4000,
    "+94 1 " * 8000,
    "077.1" * 8000,
    "salary " * 5000,
    "Rs " * 8000,
    "Rs 1," * 6000,
    "DOB" + ":" * 30000,
    "DOB: 1/1/" * 4000,
    "12 May " * 5000,
    "\u00a0" * 30000,
]


@pytest.mark.parametrize("text", HOSTILE, ids=[f"{t[:12]!r}x{len(t)}" for t in HOSTILE])
def test_hostile_input_stays_fast(text: str) -> None:
    started = time.perf_counter()
    for module in ALL_MODULES:
        module.find(text)
    assert time.perf_counter() - started < 3.0


def test_pay_word_with_other_words_between_masks_only_the_amount() -> None:
    cases = {
        "The salary of Nimal is 125,000 this year.": ["125,000"],
        "Her net pay for the month was 98,500.": ["98,500"],
        "bonus paid to Nimal in April 15000 gross": ["15000"],
        "Nimal\u2019s basic salary now is Rs 85,000/-": ["Rs 85,000/-"],
        "salary is Rs 85,000": ["Rs 85,000"],
    }
    for text, expected in cases.items():
        assert [text[s.start : s.end] for s in money.find(text)] == expected, text


def test_pay_word_reaches_five_words_not_six() -> None:
    assert money.find("bonus given to Nimal in April 15000") != []
    assert money.find("bonus given to Nimal in April again 15000") == []


def test_a_year_alone_is_not_an_amount_but_a_grouped_number_is() -> None:
    assert money.find("basic rules for 2026") == []
    assert money.find("salary is 2026") == []
    text = "salary for March 2026 was 125,000"
    assert [text[s.start : s.end] for s in money.find(text)] == ["125,000"]


def test_a_currency_symbol_takes_any_number_a_code_needs_three_digits() -> None:
    for text in ("Rs 50", "$5", "Rs. 5.50"):
        assert money.find(text) != [], text
    for text in ("PHP 8", "USD 5", "LKR 50"):
        assert money.find(text) == [], text


def test_employee_numbers_in_a_list_are_all_masked_and_the_rest_is_not() -> None:
    text = "Employee numbers 1001, 1002 and 1003 were moved to 2 teams, 3 employees and 2 managers."
    assert [text[s.start : s.end] for s in employee_no.find(text)] == ["1001", "1002", "1003"]


def test_dotted_phone_but_not_an_ip_address_or_a_decimal() -> None:
    text = "Call 077.123.4567 from 192.168.100.200, total 12345.6789."
    assert [text[s.start : s.end] for s in phone.find(text)] == ["077.123.4567"]


def test_a_single_digit_group_after_a_country_code_is_part_of_the_number() -> None:
    text = "Call +94 11 2 345 678 or +94 77 123 4567 5 times"
    assert [text[s.start : s.end] for s in phone.find(text)] == [
        "+94 11 2 345 678",
        "+94 77 123 4567",
    ]


def test_hex_codes_are_not_ids_but_dotted_digit_groups_of_12_digits_are() -> None:
    assert id_code.find("error 0x80070005 and 0XDEADBEEF12345") == []
    text = "NPWP 12.345.678.9.012.345 and build 10.0.19045.3693 on 192.168.100.200"
    assert [text[s.start : s.end] for s in id_code.find(text)] == ["12.345.678.9.012.345"]


def test_the_catch_all_skips_hex_values_but_not_other_digit_runs() -> None:
    text = "Error 0x80070005 and 0X1234567890AB for ref 12345678, not A0x87654321."
    assert [text[s.start : s.end] for s in long_number.find(text)] == ["12345678", "87654321"]


def test_a_dollar_after_letters_is_a_currency_also_after_a_pay_word() -> None:
    cases = {
        "salary is US$ 1,200": ["US$ 1,200"],
        "allowance of US$1200": ["US$1200"],
        "bonus A$ 5,000 paid": ["A$ 5,000"],
        "Pay US$5 and S$ 12": ["US$5", "S$ 12"],
    }
    for text, expected in cases.items():
        assert [text[s.start : s.end] for s in money.find(text)] == expected, text


def test_rf_and_rp_need_a_capital_but_rs_and_tk_do_not() -> None:
    for text in ("rf 100", "rp 200", "RP 200", "RF 100"):
        assert money.find(text) == [], text
    for text in ("Rf 100", "Rp 200", "rs 100", "RS 100", "tk 100", "TK 100"):
        assert money.find(text) != [], text


def test_a_count_or_code_after_a_pay_word_is_not_an_amount_but_an_amount_still_is() -> None:
    cases = {
        "Salary page gives error 404 for 125,000 staff": [],
        "The salary of Nimal is 125,000 and the pay slip 12345 failed": ["125,000"],
        "Pay slips emailed to 120 staff, bonus was 15000": ["15000"],
    }
    for text, expected in cases.items():
        assert [text[s.start : s.end] for s in money.find(text)] == expected, text


def test_normalise_never_changes_the_length() -> None:
    assert all(len(replacement) == 1 for replacement in _text._TABLE.values())
    every_key = "".join(chr(code) for code in _text._TABLE)
    assert len(_text.normalise(every_key)) == len(every_key)
    mixed = "a\u00a0b\u200ec\u00add\uff0de\r\nf\u2013g"
    assert len(_text.normalise(mixed)) == len(mixed)


def test_normalise_folds_curly_apostrophes_one_for_one() -> None:
    curly = chr(0x2019) + chr(0x2018) + chr(0x02BC)
    folded = _text.normalise(f"D{curly}Silva")
    assert folded == "D'''Silva"
    assert len(folded) == len(f"D{curly}Silva")


def test_a_grouped_amount_after_a_code_word_is_money_a_bare_run_is_not() -> None:
    cases = {
        "Salary slip shows 85,000": ["85,000"],
        "The pay slip for March shows 85,000": ["85,000"],
        "Net pay on the slip is 98,500": ["98,500"],
        "salary structure 85,000": ["85,000"],
        "Pay slip 85,000": ["85,000"],
        "The salary in this case is 85,000": ["85,000"],
        "Salary slip: Rs 85,000": ["Rs 85,000"],
        "Pay slip 12345": [],
        "Salary page gives error 404": [],
        "salary ticket 12345": [],
        "Pay component 1001": [],
        "Pay slips emailed to 1,200 staff": [],
    }
    for text, expected in cases.items():
        assert [text[s.start : s.end] for s in money.find(text)] == expected, text


def test_a_second_amount_after_a_pay_word_amount_is_masked_too() -> None:
    cases = {
        "My salary slip shows 85,000.00 but should be 90,000.00": ["85,000.00", "90,000.00"],
        "salary is 85,000 but should be 90,000 and then 95,000.50": [
            "85,000",
            "90,000",
            "95,000.50",
        ],
        "salary is 85,000. Total 1,234,567 items": ["85,000"],
        "salary 85,000 and 12345 tickets": ["85,000"],
    }
    for text, expected in cases.items():
        assert [text[s.start : s.end] for s in money.find(text)] == expected, text


def test_a_code_after_the_amount_does_not_take_the_sentence_full_stop() -> None:
    cases = {
        "Total 125,000 LKR.": ["125,000 LKR"],
        "Total 5000 Tk.": ["5000 Tk"],
        "Total 85,000 Rs.": ["85,000 Rs."],
        "baud 115200 RS-232 and 9600 RS-485": [],
    }
    for text, expected in cases.items():
        assert [text[s.start : s.end] for s in money.find(text)] == expected, text


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("Emp 204560 USD 1,200.50 was paid", ["1,200.50"]),
        ("Employee 204560 Rs 85,000 was paid", ["85,000"]),
        ("Emp 204560 Rs 85,000 Rs 85,000 was paid", ["85,000"]),
        ("Rs 85,000 Rs 90,000", ["85,000", "90,000"]),
        ("85,000 Rs 90,000 Rs", ["85,000", "90,000"]),
        ("5000 Tk 3000 Tk 2000", ["5000", "3000"]),
        ("125,000 LKR USD 1,200", ["125,000", "1,200"]),
    ],
)
def test_amounts_side_by_side_are_each_covered(text: str, values: list[str]) -> None:
    # "204560 USD" and "USD 1,200.50" overlap; the number after a trailing code must not be lost.
    spans = money.find(text)
    for value in values:
        start = text.index(value)
        assert covered(spans, start, start + len(value)), (text, value, spans)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Salary: 125000\nEmployee No: 4521", "125000"),
        ("salary is 125000\nEmployees: 12", "125000"),
        ("born on 12 May 1990\nUSD 1,200.50", "1,200.50"),
        ("Ref 1990\nUSD 1,200.50", "1,200.50"),
    ],
)
def test_a_line_break_is_not_a_space_between_a_number_and_a_unit_or_code(
    text: str, value: str
) -> None:
    start = text.index(value)
    assert covered(money.find(text), start, start + len(value)), text


def test_a_count_on_the_same_line_is_still_not_money() -> None:
    assert money.find("salary slips for 120 employees") == []
    assert money.find("The salary run covers 250 staff") == []


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("salary is 125000 Employee No: 4521", "125000"),
        ("Salary: 125000 Leave Balance: 5", "125000"),
        ("basic 85,000 User Name: kasun", "85,000"),
    ],
)
def test_a_label_after_an_amount_is_not_a_count(text: str, value: str) -> None:
    start = text.index(value)
    assert covered(money.find(text), start, start + len(value)), text


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("call5000 Tk now", "5000"),
        ("Welikala,5000 Tk now", "5000"),
        ("ref.125,000 LKR now", "125,000"),
        ("Tk.85,000 Rs now", "85,000"),
        ("x;5000 Tk now", "5000"),
        ("Employee No: 4521.125,000 LKR now", "125,000"),
        ("85,000\nLKR", "85,000"),
        ("1,25,000\nRs", "1,25,000"),
        ("204560\nUSD", "204560"),
    ],
)
def test_an_amount_before_its_currency_code_is_found_after_punctuation_or_a_line_break(
    text: str, value: str
) -> None:
    start = text.index(value)
    assert covered(money.find(text), start, start + len(value)), text


LANDLINE = "0112 345 678"


@pytest.mark.parametrize(
    "text",
    [
        f"DOB: 1990-05-12.{LANDLINE}",
        f"DOB: 1990-05-12-{LANDLINE}",
        f"Date of Birth: 12 May 1990-{LANDLINE}",
        f"DOB: 5 June 1990\u2013{LANDLINE}",
        f"born on 12 May 1990-{LANDLINE}",
        f"DOB: 05/06/1990-{LANDLINE}",
        f"salary is 125000-{LANDLINE}",
        f"USD 1,200.50-{LANDLINE}",
        f"Emp 204560-{LANDLINE}",
        f"Employee No: 4521\u2013{LANDLINE}",
        f"123456789012-{LANDLINE}",
        f"{LANDLINE}:077-123 4567",
        f"{LANDLINE}:5000 Tk",
        f"{LANDLINE}:123456789012",
    ],
)
def test_a_landline_is_found_when_glued_to_other_numbers_by_punctuation(text: str) -> None:
    start = text.index(LANDLINE)
    found = [s for module in ALL_MODULES for s in module.find(text)]
    digits = [i for i in range(start, start + len(LANDLINE)) if text[i].isdigit()]
    assert all(any(s.start <= i < s.end for s in found) for i in digits), text


# A day or month that starts with 0 after a hyphen ("2026-10-06") then a phone (task 4 re-review 3)
DATED_PHONES = [
    ("2026-10-06 077-123 4567", "077-123 4567"),
    ("2026-10-06 077-1234567", "077-1234567"),
    ("2026-10-06 011-234 5678", "011-234 5678"),
    ("4521-05 077-123 4567", "077-123 4567"),
    ("4521-05 077-1234567", "077-1234567"),
    ("Ref 12-06 077.123.4567", "077.123.4567"),
    ("v2.0.1-07 077-123 4567", "077-123 4567"),
    ("10-06 077-1234567", "077-1234567"),
    ("2026-10-06 09 30 077-123 4567", "077-123 4567"),
    ("1990-05-06 077-1234567", "077-1234567"),
    ("2026-10-06 077 123 4567", "077 123 4567"),
]


@pytest.mark.parametrize(("text", "number"), DATED_PHONES)
def test_a_phone_after_a_zero_led_day_or_month_is_found_whole(text: str, number: str) -> None:
    start = text.index(number)
    spans = phone.find(text)
    digits = [i for i in range(start, start + len(number)) if text[i].isdigit()]
    assert all(any(s.start <= i < s.end for s in spans) for i in digits), (text, spans)


@pytest.mark.parametrize(
    "text",
    ["Shift 2026-10-06 0800 1700", "2026-10-06 09 30 15 00", "10-06 0930 1500"],
)
def test_a_roster_line_after_a_date_is_not_a_phone(text: str) -> None:
    assert phone.find(text) == []


# Payroll phrasings (final review I6): only the amount is replaced, more pay words, "45k", the
# second amount of "from X to Y", Markdown and brackets between the pay word and the value.


@pytest.mark.parametrize(
    ("text", "amounts"),
    [
        ("Basic 85,000 + Fixed Allowance 15,000 = 100,000", ["85,000", "15,000", "100,000"]),
        ("Gross 1,25,000 and Net Pay 1,10,000", ["1,25,000", "1,10,000"]),
        ("My salary was reduced from 85000 to 80000.", ["85000", "80000"]),
        ("basic increased from Rs 85,000 to Rs 90,000", ["Rs 85,000", "Rs 90,000"]),
        ("salary 85000 to 120 staff", ["85000"]),
        ("He was paid 45k last month", ["45k"]),
        ("Salary(LKR) 85,000 only", ["85,000"]),
        ("Basic Salary: **85,000** and OT **4,500**", ["85,000", "4,500"]),
        ("Total 85,000.00 for March", ["85,000.00"]),
        ("balance 1.234.567,89 left", ["1.234.567,89"]),
    ],
)
def test_payroll_phrasings_mask_only_the_amounts(text: str, amounts: list[str]) -> None:
    assert [text[s.start : s.end] for s in money.find(text)] == amounts


# A value on the line under its label, how a PDF payslip or a two-column HTML table pastes
# (final re-review NB-2): a pay label alone on its line reaches over one line break (one blank
# line may come between); a line with other words after the pay word reaches only a formatted
# amount or "from" an amount. Only the amount is replaced.


@pytest.mark.parametrize(
    ("text", "amounts"),
    [
        ("Basic Salary\n85,000\nAllowance\n12,500", ["85,000", "12,500"]),
        ("Salary\n125,000\n", ["125,000"]),
        ("Hi team,\nMy details:\nBasic Salary\n85000\nPlease correct it.", ["85000"]),
        ("Gross Salary\nRs 95,000\nNet Salary\n88000", ["Rs 95,000", "88000"]),
        ("Emp No\n1045\nBasic Salary\n85000", ["85000"]),
        ("Basic Salary\t\n85,000", ["85,000"]),
        ("Basic Salary -\n85,000", ["85,000"]),
        ("Basic Salary:\n\n85,000", ["85,000"]),
        ("Basic Salary\n\n85000 per month", ["85000"]),
        ("Salary:\n85,000", ["85,000"]),
        ("Basic Salary:\r\n85,000", ["85,000"]),
        ("The basic salary is\n85,000 per month", ["85,000"]),
        ("Net pay for March\n85,000", ["85,000"]),
        ("Salary was changed\nfrom 85000 to 80000", ["85000", "80000"]),
        # alone under its label it is an amount; in a pasted table the header decides (masker)
        ("Basic Salary\n1045", ["1045"]),
        ("Salary: 125000\nEmployee No: 4521", ["125000"]),
    ],
)
def test_a_value_on_the_line_under_its_pay_label_is_an_amount(
    text: str, amounts: list[str]
) -> None:
    assert [text[s.start : s.end] for s in money.find(text)] == amounts


@pytest.mark.parametrize(
    "text",
    [
        "Salary processing fails\n500 Internal Server Error",
        "Salary error\n404",
        "Pay slip\n12345",
        "Salary report for\n2026",
        "Basic Salary\n\n\n85000",  # two blank lines: not its label
        "Basic Salary\nAllowance\nNet Pay",
        "Is the salary right?\n500 staff are asking",
        "Salary\n3 days",
    ],
)
def test_a_pay_word_reaches_no_further_over_line_breaks(text: str) -> None:
    assert money.find(text) == []


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("Tel\n712 3456", "712 3456"),
        ("Contact No\n7771234", "7771234"),
        ("Mobile:\n\n712 3456", "712 3456"),
        ("My details\nPhone -\n330 1234\nThanks", "330 1234"),
    ],
)
def test_a_local_number_on_the_line_under_a_phone_label_is_a_phone(text: str, number: str) -> None:
    start = text.index(number)
    assert [(s.start, s.end) for s in phone.find(text)] == [(start, start + len(number))]


@pytest.mark.parametrize(
    "text",
    [
        "Mobile app crashes\n7771234 times",
        "Tel\n2026-10-06",
        "Phone\n7771234 is the ticket",  # the value must stand alone on its line
        "Tel\n\n\n7771234",
    ],
)
def test_a_phone_label_reaches_only_a_value_alone_on_the_next_line(text: str) -> None:
    assert phone.find(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "85,000 Rs-0112 345 678",
        "for 85,000 Rs-125,000 LKR",
        "85,000 Rs\u20132026-10-06 077-123 4567",
        "1,25,000.50 Rs-5000 Tk",
    ],
)
def test_a_grouped_amount_before_rs_and_a_hyphen_is_still_money(text: str) -> None:
    value = text.split(" Rs")[0].split()[-1]
    start = text.index(value)
    assert covered(money.find(text), start, start + len(value)), text


def test_a_serial_port_after_a_bare_number_is_still_not_money() -> None:
    assert money.find("baud 115200 RS-232 and 9600 RS-485") == []


# --- a number of 5 to 7 digits alone on its line or in its cell (decision 13) ---


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("110955", ["110955"]),
        ("list:\n 110955 \n Mr. X\n\n111052\n", ["110955", "111052"]),
        ("110955\r\nnext", ["110955"]),
        ("a\t110955\tb", ["110955"]),
        ("| 1109556 | Name |", ["1109556"]),
        ("\u00a0110955\u00a0\n", ["110955"]),
    ],
)
def test_number_alone_on_its_line_or_cell_is_masked(text: str, numbers: list[str]) -> None:
    from kb_core.masking.patterns import long_number

    assert [text[s.start : s.end] for s in long_number.find(text)] == numbers


@pytest.mark.parametrize(
    "text",
    [
        "2026",  # four digits: a year, an error code
        "error 110955 occurred",  # inside a sentence
        "Version 110955",
        "110955 days",
    ],
)
def test_short_or_inline_number_is_left(text: str) -> None:
    from kb_core.masking.patterns import long_number

    assert long_number.find(text) == []
