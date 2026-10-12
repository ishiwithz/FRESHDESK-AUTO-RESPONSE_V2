"""Seeded fuzz: random ticket-like texts built from known names and pattern values.

Every composition goes through the real masker (Presidio and all). No value that the masker is
bound to know about (a known name or company, a date of birth, an amount, an e-mail address, a
phone or an employee number) may survive in the output, whatever stands next to it: line breaks,
labels, greetings, courtesy phrases, allow-listed terms or literal placeholders. Synthetic values
only. The seed is fixed, so a failure is reproducible.
"""

import random

import pytest

from kb_core.masking.known import KnownValues
from kb_core.masking.masker import PiiMasker

pytestmark = pytest.mark.usefixtures("name_analyzer")

SEED = 20261011
COMPOSITIONS = 300

KNOWN = KnownValues(
    people=("Kamal Fernando", "Nimal Perera", "June Reyes"),
    emails=("kamal.f@example.com",),
    phones=("+94771234567",),
    companies=("Zephyrix Pvt Ltd",),
)

# (text as written, values that must not survive)
PLANTED: list[tuple[str, list[str]]] = [
    ("Kamal Fernando", ["Kamal", "Fernando"]),
    ("Nimal Perera", ["Nimal", "Perera"]),
    ("June Reyes", ["June", "Reyes"]),
    ("Kamal", ["Kamal"]),
    ("Perera", ["Perera"]),
    ("Mr Perera", ["Perera"]),
    ("Zephyrix", ["Zephyrix"]),
    ("Zephyrix Pvt Ltd", ["Zephyrix"]),
    ("kamal.f@example.com", ["kamal.f@example.com"]),
    ("0771234567", ["771234567"]),
    ("DOB: 1990-05-12", ["1990-05-12"]),
    ("Date of Birth: 12 May 1990", ["12 May 1990"]),
    ("DOB: 5 June 1990", ["5 June 1990"]),
    ("born on 12 May 1990", ["12 May 1990"]),
    ("DOB: 05/06/1990", ["05/06/1990"]),
    ("Rs 85,000", ["85,000"]),
    ("LKR 125,000.00", ["125,000.00"]),
    ("salary is 125000", ["125000"]),
    ("USD 1,200.50", ["1,200.50"]),
    ("kasun.perera@acmelanka.example", ["kasun.perera@acmelanka.example"]),
    ("np@example.com", ["np@example.com"]),
    ("+94 77 123 4567", ["123 4567"]),
    ("077-123 4567", ["123 4567"]),
    ("Emp 204560", ["204560"]),
    ("Employee No: 4521", ["4521"]),
    ("0112 345 678", ["345 678"]),
    ("5000 Tk", ["5000"]),
    ("125,000 LKR", ["125,000"]),
    ("85,000 Rs", ["85,000"]),
    ("123456789012", ["123456789012"]),
    ("123456789V", ["123456789V"]),
    ("Hi-Kamal Fernando", ["Kamal", "Fernando"]),
    ("Kamal Fernando-HR", ["Kamal", "Fernando"]),
    ("2026-10-06 077-123 4567", ["123 4567"]),
    ("Ref 2219-05 077-1234567", ["1234567"]),
    ("2026-10-06 09 30 077-123 4567", ["123 4567"]),
    # pasted tables (final review C1), on lines of their own
    (
        "\nEmp No\tName\tBasic Salary\n2045\tSunethra Dias\t85,000.00\n",
        ["2045", "Sunethra", "Dias", "85,000.00"],
    ),
    (
        "\n| Emp No | Name | Net Pay |\n|---|---|---|\n| 2046 | Rohan Abeyratne | 41,250.75 |\n",
        ["2046", "Rohan", "Abeyratne", "41,250.75"],
    ),
    (
        "\nEmp No\nName\nBasic\n2047\nNilmini Herath\n92500\n",
        ["2047", "Nilmini", "Herath", "92500"],
    ),
    # a value on the line under its label (final re-review NB-2), on lines of their own
    ("\nBasic Salary\n86,500\nAllowance\n11,250\n", ["86,500", "11,250"]),
    ("\nSalary\n93100\n", ["93100"]),
    ("\nBasic Salary -\n\n87500\n", ["87500"]),
    ("\nThe basic salary is\n86,750 per month\n", ["86,750"]),
    ("\nNet pay for March\n88,400\n", ["88,400"]),
    ("\nSalary was changed\nfrom 84000 to 82000\n", ["84000", "82000"]),
    ("\nTel\n712 3344\n", ["712 3344"]),
]

FILLER = [
    "Thanks",
    "Hi",
    "Dear",
    "Regards,",
    "Thanks In Advance",
    "Thank you",
    "Name:",
    "Employee:",
    "Contact",
    "the",
    "please",
    "see",
    "My",
    "for",
    "-",
    ":",
    ",",
    "Leave Balance",
    "Grace Period",
    "<PERSON_7>",
    "<EMAIL_3>",
    "<PERSON_1>",
]
SEPARATORS = [" ", " ", " ", "\n", "\n\n", ", ", " - ", " / "]
# Punctuation with no space around it ("call.0771234567", "Welikala,5000 Tk", "x-Kamal Fernando").
GLUE = [".", ",", "-", ":", ";", "(", ")", '"', "'", chr(0x2013), "\n- ", "\n> "]


def compose(rng: random.Random) -> tuple[str, list[str]]:
    pieces: list[str] = []
    values: list[str] = []
    for _ in range(rng.randint(4, 9)):
        if rng.random() < 0.6:
            text, must_go = rng.choice(PLANTED)
            values.extend(must_go)
        else:
            text = rng.choice(FILLER)
        pieces.append(text)
        pieces.append(rng.choice(GLUE if rng.random() < 0.35 else SEPARATORS))
    # A full stop or hyphen glued to an address is read as part of it ("a@x.example-b@x.example" is
    # one address and a half, a known limitation of the e-mail pattern); use a space there.
    for i in range(1, len(pieces) - 1, 2):
        if pieces[i] in {".", "-"} and ("@" in pieces[i - 1] or "@" in pieces[i + 1]):
            pieces[i] = " "
    return "".join(pieces[:-1]), values


def test_no_planted_value_survives_random_compositions(masker: PiiMasker) -> None:
    rng = random.Random(SEED)
    failures = []
    for _ in range(COMPOSITIONS):
        text, values = compose(rng)
        out = masker.session(KNOWN).mask(text).text
        survivors = [v for v in values if v.casefold() in out.casefold()]
        if survivors:
            failures.append((text, out, survivors))
    assert failures == [], f"{len(failures)} of {COMPOSITIONS} compositions leaked: {failures[:3]}"


def test_the_compositions_are_reproducible() -> None:
    assert compose(random.Random(SEED)) == compose(random.Random(SEED))
    texts = {compose(random.Random(SEED + i))[0] for i in range(50)}
    assert len(texts) > 40
