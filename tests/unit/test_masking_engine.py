"""Span engine: overlap resolution, placeholder numbering, applying spans (synthetic text)."""

from itertools import pairwise
from typing import get_args

import pytest

from kb_core.masking.engine import PLACEHOLDER_RE, Kind, Numbering, Span, apply, resolve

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


def test_overlap_lower_layer_then_longer_wins() -> None:
    text = "mail nimal.perera@example.com now"
    spans = [Span(5, 29, "EMAIL", 2), Span(5, 16, "PERSON", 4)]
    assert resolve(spans, text) == [Span(5, 29, "EMAIL", 2)]
    assert resolve([Span(0, 12, "NUMBER", 5), Span(0, 10, "PHONE", 2)], "0771234567123") == [
        Span(0, 10, "PHONE", 2)
    ]


def test_overlap_same_layer_longer_wins_whatever_the_input_order() -> None:
    text = "x" * 20
    short, long = Span(2, 6, "PERSON", 4), Span(0, 10, "COMPANY", 4)
    assert resolve([short, long], text) == [long]
    assert resolve([long, short], text) == [long]


def test_overlap_same_layer_and_length_earlier_start_wins() -> None:
    text = "x" * 20
    early, late = Span(0, 6, "PERSON", 4), Span(3, 9, "COMPANY", 4)
    assert resolve([late, early], text) == [early]


def test_identical_spans_collapse_to_one() -> None:
    text = "x" * 10
    assert resolve([Span(1, 4, "PERSON", 4), Span(1, 4, "PERSON", 4)], text) == [
        Span(1, 4, "PERSON", 4)
    ]


def test_a_lower_layer_span_beats_two_neighbours_it_overlaps() -> None:
    text = "x" * 30
    big = Span(4, 20, "EMAIL", 2)
    left, right = Span(0, 8, "PERSON", 4), Span(16, 28, "PERSON", 4)
    assert resolve([left, right, big], text) == [big]


def test_result_is_sorted_and_non_overlapping() -> None:
    text = "x" * 40
    spans = [Span(30, 35, "NUMBER", 5), Span(0, 5, "PERSON", 4), Span(10, 20, "EMAIL", 2)]
    out = resolve(spans, text)
    assert out == sorted(out, key=lambda s: s.start)
    assert all(a.end <= b.start for a, b in pairwise(out))
    assert len(out) == 3


def test_touching_spans_do_not_overlap() -> None:
    text = "x" * 10
    spans = [Span(0, 5, "PERSON", 4), Span(5, 10, "COMPANY", 4)]
    assert resolve(spans, text) == spans


def test_empty_spans_are_dropped() -> None:
    assert resolve([Span(3, 3, "PERSON", 4), Span(5, 2, "PERSON", 4)], "x" * 10) == []


def test_resolve_accepts_any_iterable() -> None:
    assert resolve(iter([Span(0, 2, "PERSON", 4)]), "ab") == [Span(0, 2, "PERSON", 4)]


@pytest.mark.parametrize("span", [Span(-1, 3, "PERSON", 4), Span(2, 11, "PERSON", 4)])
def test_resolve_refuses_spans_outside_the_text(span: Span) -> None:
    with pytest.raises(ValueError, match="outside"):
        resolve([span], "x" * 10)


def test_existing_placeholder_is_kept() -> None:
    assert resolve([Span(3, 13, "PERSON", 4)], "Hi <PERSON_1>") == []


def test_a_span_overlapping_a_placeholder_at_all_is_dropped() -> None:
    text = "Hi <PERSON_1> Perera"
    # starts before, ends inside / starts inside, ends after / swallows the placeholder whole
    assert resolve([Span(0, 6, "PERSON", 4)], text) == []
    assert resolve([Span(8, 20, "PERSON", 4)], text) == []
    assert resolve([Span(0, 20, "PERSON", 4)], text) == []
    assert resolve([Span(14, 20, "PERSON", 4)], text) == [Span(14, 20, "PERSON", 4)]


def test_a_span_touching_a_placeholder_is_kept() -> None:
    text = "<PERSON_1>Perera"
    assert resolve([Span(10, 16, "PERSON", 4)], text) == [Span(10, 16, "PERSON", 4)]


def test_a_dropped_placeholder_span_does_not_shadow_a_lower_priority_one() -> None:
    text = "<PERSON_1>Kasun"
    on_placeholder = Span(5, 15, "PERSON", 1)  # beats the next one, but hits the placeholder
    clear = Span(10, 15, "PERSON", 4)
    assert resolve([on_placeholder, clear], text) == [clear]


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
    assert resolve([Span(3, 13, "PERSON", 4)], "Hi <PERSON_1>") == []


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


def test_apply_replaces_spans_and_numbers_by_first_appearance() -> None:
    text = "Mail a@x.com or call 077 123 4567; again A@X.com"
    spans = resolve(
        [
            Span(5, 12, "EMAIL", 2),
            Span(21, 33, "PHONE", 2),
            Span(41, 48, "EMAIL", 2),
        ],
        text,
    )
    n = Numbering()
    assert apply(text, spans, n) == "Mail <EMAIL_1> or call <PHONE_1>; again <EMAIL_1>"
    assert dict(n.mapping) == {"<EMAIL_1>": "a@x.com", "<PHONE_1>": "077 123 4567"}


def test_apply_without_spans_returns_the_text_unchanged() -> None:
    assert apply("nothing to hide", [], Numbering()) == "nothing to hide"


def test_apply_shares_numbering_across_texts() -> None:
    n = Numbering()
    first = apply("a@x.com", [Span(0, 7, "EMAIL", 2)], n)
    second = apply("hi b@y.org and a@x.com", [Span(3, 10, "EMAIL", 2), Span(15, 22, "EMAIL", 2)], n)
    assert first == "<EMAIL_1>"
    assert second == "hi <EMAIL_2> and <EMAIL_1>"


def test_apply_leaves_no_original_value_behind() -> None:
    text = "Nimal Perera (nimal.perera@example.com) asked Nimal about 0771234567"
    spans = resolve(
        [
            Span(0, 12, "PERSON", 4),
            Span(14, 38, "EMAIL", 2),
            Span(46, 51, "PERSON", 4),
            Span(58, 68, "PHONE", 2),
        ],
        text,
    )
    out = apply(text, spans, Numbering())
    assert out == "<PERSON_1> (<EMAIL_1>) asked <PERSON_1> about <PHONE_1>"
    for secret in ("Nimal", "Perera", "example.com", "0771234567"):
        assert secret not in out


def test_apply_refuses_overlapping_or_unsorted_spans() -> None:
    text = "x" * 20
    with pytest.raises(ValueError, match="resolve"):
        apply(text, [Span(0, 8, "PERSON", 4), Span(4, 12, "PERSON", 4)], Numbering())
    with pytest.raises(ValueError, match="resolve"):
        apply(text, [Span(10, 12, "PERSON", 4), Span(0, 2, "PERSON", 4)], Numbering())


def test_apply_refuses_empty_spans() -> None:
    with pytest.raises(ValueError, match="resolve"):
        apply("some text", [Span(3, 3, "PERSON", 4)], Numbering())


def test_apply_refuses_spans_outside_the_text() -> None:
    with pytest.raises(ValueError, match="outside"):
        apply("short", [Span(2, 9, "PERSON", 4)], Numbering())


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
