"""Span engine: the kinds, the placeholder pattern and placeholder numbering (synthetic text)."""

from typing import get_args

import pytest

from kb_core.masking.engine import PLACEHOLDER_RE, Kind, Numbering

ALL_KINDS: tuple[str, ...] = get_args(Kind.__value__)


def test_there_are_nine_kinds() -> None:
    assert set(ALL_KINDS) == {
        "PERSON",
        "EMAIL",
        "PHONE",
        "NATIONAL_ID",
        "EMPLOYEE_ID",
        "AMOUNT",
        "COMPANY",
        "DOB",
        "NUMBER",
    }


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_placeholder_re_matches_every_kind(kind: str) -> None:
    m = PLACEHOLDER_RE.fullmatch(f"<{kind}_12>")
    assert m is not None and m["kind"] == kind and m["n"] == "12"


@pytest.mark.parametrize(
    "text",
    [
        "<PERSON>",
        "<PERSON_>",
        "<person_1>",
        "<FOO_1>",
        "<PERSON_1",
        "PERSON_1>",
        "<PERSON_1234567>",
    ],
)
def test_placeholder_re_rejects_lookalikes(text: str) -> None:
    assert PLACEHOLDER_RE.search(text) is None


def test_numbering_is_consistent_and_person_parts_reuse() -> None:
    n = Numbering()
    assert n.placeholder("PERSON", "Nimal Perera") == "<PERSON_1>"
    assert n.placeholder("PERSON", "nimal") == "<PERSON_1>"
    assert n.placeholder("PERSON", "Kasun Silva") == "<PERSON_2>"
    assert n.placeholder("PHONE", "+94 77 123 4567") == n.placeholder("PHONE", "+94771234567")
    assert n.placeholder("PHONE", "+94 77 123 4567") == "<PHONE_1>"
    assert n.mapping["<PERSON_1>"] == "Nimal Perera"


def test_numbering_counts_each_kind_separately() -> None:
    n = Numbering()
    assert n.placeholder("EMAIL", "a@x.com") == "<EMAIL_1>"
    assert n.placeholder("PERSON", "Nimal") == "<PERSON_1>"
    assert n.placeholder("EMAIL", "b@x.com") == "<EMAIL_2>"
    assert n.placeholder("NUMBER", "12345678") == "<NUMBER_1>"


def test_numbering_ignores_case_and_whitespace_differences() -> None:
    n = Numbering()
    first = n.placeholder("COMPANY", "Acme  Holdings")
    assert n.placeholder("COMPANY", "ACME holdings") == first
    assert n.placeholder("COMPANY", "acme\nholdings ") == first
    assert n.placeholder("COMPANY", "Acme Trading") == "<COMPANY_2>"


def test_phone_numbering_uses_digits_only() -> None:
    n = Numbering()
    assert n.placeholder("PHONE", "077-123-4567") == "<PHONE_1>"
    assert n.placeholder("PHONE", "(077) 123 4567") == "<PHONE_1>"
    assert n.placeholder("PHONE", "077 123 9999") == "<PHONE_2>"


def test_digits_are_only_normalised_for_phones() -> None:
    n = Numbering()
    assert n.placeholder("NATIONAL_ID", "12-3456789-0") == "<NATIONAL_ID_1>"
    assert n.placeholder("NATIONAL_ID", "1234567890") == "<NATIONAL_ID_2>"


def test_person_reuse_needs_every_word_to_be_known() -> None:
    n = Numbering()
    assert n.placeholder("PERSON", "Nimal Perera") == "<PERSON_1>"
    assert n.placeholder("PERSON", "Nimal Silva") == "<PERSON_2>"
    assert n.placeholder("PERSON", "Perera") == "<PERSON_1>"
    assert n.placeholder("PERSON", "Perera Silva") == "<PERSON_3>"


def test_person_reuse_ignores_punctuation_and_case() -> None:
    n = Numbering()
    assert n.placeholder("PERSON", "Dr. Nimal Perera") == "<PERSON_1>"
    assert n.placeholder("PERSON", "PERERA,") == "<PERSON_1>"
    assert n.placeholder("PERSON", "nimal") == "<PERSON_1>"


def test_a_fuller_name_after_a_part_is_a_new_person() -> None:
    n = Numbering()
    assert n.placeholder("PERSON", "Nimal") == "<PERSON_1>"
    assert n.placeholder("PERSON", "Nimal Perera") == "<PERSON_2>"
    assert n.placeholder("PERSON", "Nimal") == "<PERSON_1>"


def test_person_reuse_does_not_apply_to_other_kinds() -> None:
    n = Numbering()
    assert n.placeholder("COMPANY", "Acme Holdings") == "<COMPANY_1>"
    assert n.placeholder("COMPANY", "Acme") == "<COMPANY_2>"


def test_a_person_value_without_words_is_matched_exactly() -> None:
    n = Numbering()
    assert n.placeholder("PERSON", "Nimal") == "<PERSON_1>"
    assert n.placeholder("PERSON", "...") == "<PERSON_2>"
    assert n.placeholder("PERSON", "...") == "<PERSON_2>"


def test_mapping_is_a_read_only_live_view_of_first_surface_forms() -> None:
    n = Numbering()
    view = n.mapping
    n.placeholder("EMAIL", "Nimal@Example.com")
    n.placeholder("EMAIL", "nimal@example.com")
    assert dict(view) == {"<EMAIL_1>": "Nimal@Example.com"}
    with pytest.raises(TypeError):
        n.mapping["<EMAIL_9>"] = "x"  # type: ignore[index]


def test_existing_placeholders_are_kept_and_reserved() -> None:
    n = Numbering()
    n.reserve("Hi <PERSON_1>")
    assert n.placeholder("PERSON", "Kasun") == "<PERSON_2>"


def test_reserve_takes_the_highest_number_per_kind() -> None:
    n = Numbering()
    n.reserve("<EMAIL_3> <EMAIL_1> <PHONE_2> and <PERSON_7>")
    n.reserve("<EMAIL_2>")
    assert n.placeholder("EMAIL", "a@x.com") == "<EMAIL_4>"
    assert n.placeholder("PHONE", "0771234567") == "<PHONE_3>"
    assert n.placeholder("PERSON", "Kasun") == "<PERSON_8>"
    assert n.placeholder("NUMBER", "12345678") == "<NUMBER_1>"


def test_reserved_placeholders_have_no_mapping_entry() -> None:
    n = Numbering()
    n.reserve("Hi <PERSON_1>")
    assert dict(n.mapping) == {}


def test_reserve_ignores_numbers_too_long_to_be_placeholders() -> None:
    n = Numbering()
    n.reserve("<PERSON_" + "9" * 5000 + ">")
    assert n.placeholder("PERSON", "Kasun") == "<PERSON_1>"


def test_an_exact_person_never_reuses_a_fuller_name_and_is_not_reused_by_parts() -> None:
    n = Numbering()
    assert n.placeholder("PERSON", "Nimal Silva") == "<PERSON_1>"
    assert n.placeholder("PERSON", "Nimal", exact=True) == "<PERSON_2>"  # not <PERSON_1>
    assert n.placeholder("PERSON", "nimal") == "<PERSON_2>"  # the same word again: same number
    assert n.placeholder("PERSON", "Silva") == "<PERSON_1>"  # parts still find the fuller name
    assert n.mapping["<PERSON_2>"] == "Nimal"


def test_an_exact_person_is_not_a_part_of_a_later_fuller_name() -> None:
    n = Numbering()
    assert n.placeholder("PERSON", "Nimal", exact=True) == "<PERSON_1>"
    assert n.placeholder("PERSON", "Nimal Silva") == "<PERSON_2>"
    assert n.placeholder("PERSON", "Silva") == "<PERSON_2>"
