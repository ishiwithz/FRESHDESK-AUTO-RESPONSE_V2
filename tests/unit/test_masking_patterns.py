"""Common patterns (layer 2) and the 8-digit catch-all (layer 5). Synthetic values only.

Every value sits in a sentence ("Please check {v} today."). A must-mask value has to be covered
by a span from the module for its kind; a near-miss must produce no span from any module.
"""

import re
import time

import pytest

from kb_core.masking import patterns
from kb_core.masking.engine import Span
from kb_core.masking.patterns import dob, email, employee_no, id_code, long_number, money, phone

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
]

# The same kinds of value written the way mail clients write them: no-break and other Unicode
# spaces, en and em dashes, a line break between the label and the number.
TYPOGRAPHY = [
    ("PHONE", "+94\u00a077\u00a0123\u00a04567"),
    ("PHONE", "077\u2013123\u00a04567"),
    ("PHONE", "077\u2014123 4567"),
    ("PHONE", "+94\u202f77\u2009123\u20074567"),
    ("PHONE", "+94\u200b77\u200b1234567"),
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
    ("NATIONAL_ID", "94-77-123-4567"),
    ("NATIONAL_ID", "PO12345"),
    ("NATIONAL_ID", "ID_123456"),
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


def assert_masks(kind: str, value: str) -> None:
    """The module for `kind` covers `value` (employee numbers: exactly the digits)."""
    module = MODULES[kind]
    text = sentence(value)
    spans = module.find(text)
    assert all(s.kind == kind and s.layer == module.LAYER for s in spans)
    start = text.index(value)
    if kind == "EMPLOYEE_ID":
        digits = [m.group() for m in re.finditer(r"\d+", value)]
        assert [text[s.start : s.end] for s in spans] == digits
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


def test_pay_word_span_includes_the_word_but_a_currency_span_only_the_amount() -> None:
    text = "Her salary is 125000 and her allowance is Rs. 7,500/- per month."
    assert [text[s.start : s.end] for s in money.find(text)] == [
        "salary is 125000",
        "Rs. 7,500/-",
    ]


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
