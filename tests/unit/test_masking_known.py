"""Layer 1: known Freshdesk values. Synthetic names, numbers and addresses only."""

import pytest

from kb_core.masking import known
from kb_core.masking.engine import Span
from kb_core.masking.known import KnownValues


def covered(text: str, kv: KnownValues) -> list[tuple[str, str]]:
    """(kind, matched text) for every span, in text order."""
    return [(s.kind, text[s.start : s.end]) for s in known.find(text, kv)]


def test_known_values_exact_case_insensitive() -> None:
    kv = KnownValues(
        people=("Nimal Perera",),
        emails=("np@example.com",),
        phones=("+94771234567",),
        companies=("Acme Lanka (Pvt) Ltd",),
    )
    text = "NIMAL PERERA of acme lanka (pvt) ltd, NP@example.com, call 0771234567"
    kinds = sorted(s.kind for s in known.find(text, kv))
    assert kinds == ["COMPANY", "EMAIL", "PERSON", "PHONE"]


def test_each_kind_covers_the_text_as_written() -> None:
    kv = KnownValues(
        people=("Nimal Perera",),
        emails=("np@example.com",),
        phones=("+94771234567",),
        companies=("Acme Lanka (Pvt) Ltd",),
    )
    text = "NIMAL PERERA of acme lanka (pvt) ltd, NP@example.com, call 0771234567"
    assert covered(text, kv) == [
        ("PERSON", "NIMAL PERERA"),
        ("COMPANY", "acme lanka (pvt) ltd"),
        ("EMAIL", "NP@example.com"),
        ("PHONE", "0771234567"),
    ]


def test_spans_are_layer_one() -> None:
    spans = known.find("Nimal Perera", KnownValues(people=("Nimal Perera",)))
    assert spans == [Span(0, 12, "PERSON", 1)]


def test_nothing_known_finds_nothing() -> None:
    assert known.find("Nimal Perera 0771234567 np@example.com", KnownValues()) == []


@pytest.mark.parametrize(
    "text",
    ["Nimala Perera", "xNimal Perera", "Nimal Pererasinghe", "Nimal-Perera", "Nimal Perera-Silva"],
)
def test_names_are_word_bounded(text: str) -> None:
    assert known.find(text, KnownValues(people=("Nimal Perera",))) == []


@pytest.mark.parametrize(
    "text",
    ["Nimal Perera's request", "(Nimal Perera)", "Nimal Perera.", "by Nimal Perera, a clerk"],
)
def test_names_next_to_punctuation_match(text: str) -> None:
    assert [t for _, t in covered(text, KnownValues(people=("Nimal Perera",)))] == ["Nimal Perera"]


@pytest.mark.parametrize(
    "text", ["Nimal   Perera", "Nimal\nPerera", "Nimal\r\n  Perera", "Nimal\u00a0Perera"]
)
def test_white_space_inside_a_value_is_flexible(text: str) -> None:
    assert [t for _, t in covered(text, KnownValues(people=("Nimal Perera",)))] == [text]


def test_white_space_in_the_known_value_is_flexible_too() -> None:
    kv = KnownValues(people=("  Nimal \t Perera ",))
    assert [t for _, t in covered("Nimal Perera", kv)] == ["Nimal Perera"]


def test_values_shorter_than_two_characters_are_ignored() -> None:
    kv = KnownValues(people=("A", "", "   "), companies=("X",), phones=("7",), emails=("@",))
    assert known.find("A a X x 7 @ A", kv) == []


def test_two_character_values_are_used() -> None:
    assert covered("ask Jo now", KnownValues(people=("Jo",))) == [("PERSON", "Jo")]


def test_regex_characters_in_values_are_literal() -> None:
    kv = KnownValues(companies=("A.B [Pvt] (C+D)",))
    assert covered("AxB [Pvt] (C+D)", kv) == []
    assert covered("a.b [pvt] (c+d) here", kv) == [("COMPANY", "a.b [pvt] (c+d)")]


def test_company_ending_in_a_full_stop() -> None:
    assert covered("from Acme Inc. today", KnownValues(companies=("Acme Inc.",))) == [
        ("COMPANY", "Acme Inc.")
    ]


def test_the_longest_overlapping_value_wins() -> None:
    kv = KnownValues(people=("Nimal", "Nimal Perera", "perera"))
    assert known.find("Nimal Perera", kv) == [Span(0, 12, "PERSON", 1)]


def test_repeated_and_duplicate_values_give_one_span_each() -> None:
    kv = KnownValues(people=("Nimal", "NIMAL"))
    assert known.find("Nimal and nimal", kv) == [Span(0, 5, "PERSON", 1), Span(10, 15, "PERSON", 1)]


def test_spans_come_back_in_text_order() -> None:
    kv = KnownValues(people=("Zed",), emails=("a@example.com",), companies=("Acme",))
    spans = known.find("Zed, Acme, a@example.com", kv)
    assert [s.start for s in spans] == sorted(s.start for s in spans)


# e-mail addresses


@pytest.mark.parametrize(
    ("text", "matched"),
    [
        ("np@example.com", "np@example.com"),
        ("NP@EXAMPLE.COM", "NP@EXAMPLE.COM"),
        ("<np@example.com>", "np@example.com"),
        ("mailto:np@example.com.", "np@example.com"),
        ("(np@example.com)", "np@example.com"),
    ],
)
def test_emails_match(text: str, matched: str) -> None:
    assert covered(text, KnownValues(emails=("np@example.com",))) == [("EMAIL", matched)]


@pytest.mark.parametrize(
    "text",
    [
        "a.np@example.com",
        "xnp@example.com",
        "np@example.com.au",
        "np@example.comx",
        "np@example.com-x",
    ],
)
def test_part_of_another_address_is_not_a_match(text: str) -> None:
    assert known.find(text, KnownValues(emails=("np@example.com",))) == []


# phone numbers


@pytest.mark.parametrize(
    "written",
    [
        "0771234567",
        "+94771234567",
        "+94 77 123 4567",
        "077 123 4567",
        "077-1234567",
        "077.123.4567",
        "(077) 123 4567",
        "94771234567",
        "94 77 123 4567",
        "(+94) 77 123 4567",
        "077\u00a0123\u00a04567",
        "077\u2013123\u20134567",
    ],
)
def test_a_phone_matches_any_way_of_writing_its_digits(written: str) -> None:
    kv = KnownValues(phones=("+94771234567",))
    text = f"Please call {written} today."
    assert covered(text, kv) == [("PHONE", written)]


@pytest.mark.parametrize(
    "known_form", ["0771234567", "+94 77 123 4567", "077-123 4567", "(077) 1234567"]
)
def test_the_known_phone_can_be_written_any_way_too(known_form: str) -> None:
    text = "mobile 94771234567 here"
    assert covered(text, KnownValues(phones=(known_form,))) == [("PHONE", "94771234567")]


@pytest.mark.parametrize(
    "text",
    [
        "call 0771234568",
        "call 0112345678",
        "call 771234",
        "ticket 12345",
        "call 077 123 456",
        "code 0771234567890",
    ],
)
def test_other_numbers_are_not_the_known_phone(text: str) -> None:
    assert known.find(text, KnownValues(phones=("+94771234567",))) == []


def test_two_numbers_in_a_row_are_told_apart() -> None:
    text = "call 0771234567 0112345678 please"
    first = covered(text, KnownValues(phones=("0771234567",)))
    second = covered(text, KnownValues(phones=("0112345678",)))
    assert first == [("PHONE", "0771234567")]
    assert second == [("PHONE", "0112345678")]


def test_a_year_in_front_is_not_taken_as_a_country_code() -> None:
    kv = KnownValues(phones=("771234567",))
    assert covered("in 2026 771234567", kv) == [("PHONE", "771234567")]


def test_a_leading_zero_number_takes_no_country_code_from_a_neighbour() -> None:
    kv = KnownValues(phones=("0771234567",))
    assert covered("on 12 0771234567", kv) == [("PHONE", "0771234567")]


def test_digits_do_not_join_across_a_line_break() -> None:
    kv = KnownValues(phones=("0771234567",))
    text = "ref 0771\n234567"
    assert known.find(text, kv) == []


def test_a_short_phone_is_matched_as_written_only() -> None:
    kv = KnownValues(phones=("12345",))
    assert covered("ext 12345 only", kv) == [("PHONE", "12345")]
    assert known.find("ext 0012345 or 1 2 3 4 5", kv) == []


def test_a_seven_digit_local_number_matches_with_a_country_code_in_the_text() -> None:
    kv = KnownValues(phones=("7771234",))
    assert covered("call +960 7771234 now", kv) == [("PHONE", "+960 7771234")]


def test_a_longer_run_ending_in_the_same_nine_digits_is_covered_whole() -> None:
    kv = KnownValues(phones=("0771234567",))
    assert covered("order 9990771234567", kv) == [("PHONE", "9990771234567")]


def test_an_empty_text_finds_nothing() -> None:
    assert known.find("", KnownValues(people=("Nimal",), phones=("0771234567",))) == []
