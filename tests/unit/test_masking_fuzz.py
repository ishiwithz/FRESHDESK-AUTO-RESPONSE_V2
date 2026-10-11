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
        pieces.append(rng.choice(SEPARATORS))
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
