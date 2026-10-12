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
    ("text", "masked"),
    [
        ("Nimala Perera", ["Perera"]),
        ("xNimal Perera", ["Perera"]),
        ("Nimal Pererasinghe", ["Nimal"]),
        ("Nimal-Perera", ["Nimal", "Perera"]),
        ("Nimal Perera-Silva", ["Nimal Perera"]),
    ],
)
def test_names_are_word_bounded(text: str, masked: list[str]) -> None:
    # The whole name is never found inside longer words; only its own words, as whole words.
    assert [t for _, t in covered(text, KnownValues(people=("Nimal Perera",)))] == masked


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
    assert known.find("Nimal and NIMAL", kv) == [Span(0, 5, "PERSON", 1), Span(10, 15, "PERSON", 1)]


def test_spans_come_back_in_text_order() -> None:
    kv = KnownValues(people=("Zed",), emails=("a@example.com",), companies=("Acme",))
    spans = known.find("Zed, Acme, a@example.com", kv)
    assert [s.start for s in spans] == sorted(s.start for s in spans)


# a single word that is also an everyday word

COMMON_WORD_TEXT = "You may apply in May. I will see Will, and WILL too."


def test_a_one_word_person_matches_as_written_not_as_a_common_word() -> None:
    assert covered(COMMON_WORD_TEXT, KnownValues(people=("May",))) == [("PERSON", "May")]
    assert covered(COMMON_WORD_TEXT, KnownValues(people=("Will",))) == [
        ("PERSON", "Will"),
        ("PERSON", "WILL"),
    ]


def test_a_one_word_person_is_also_found_capitalised_or_in_capitals() -> None:
    # Freshdesk often holds "kasun"; the ticket writes "Kasun" or "KASUN".
    text = "kasun, Kasun and KASUN, but not kAsun"
    assert [t for _, t in covered(text, KnownValues(people=("kasun",)))] == [
        "kasun",
        "Kasun",
        "KASUN",
    ]


def test_a_person_with_two_words_stays_case_insensitive() -> None:
    kv = KnownValues(people=("May Fernando",))
    assert [t for _, t in covered("may fernando, MAY FERNANDO", kv)] == [
        "may fernando",
        "MAY FERNANDO",
    ]


def test_a_one_word_company_or_email_stays_case_insensitive() -> None:
    kv = KnownValues(companies=("Acmecorp",), emails=("Np@Example.com",))
    assert [t for _, t in covered("ACMECORP and np@example.COM", kv)] == [
        "ACMECORP",
        "np@example.COM",
    ]


# curly and straight apostrophes

QUOTES = [chr(0x2019), chr(0x2018), chr(0x02BC)]


@pytest.mark.parametrize("quote", QUOTES)
def test_a_curly_apostrophe_in_the_text_matches_a_straight_one_in_the_value(quote: str) -> None:
    text = f"asked by Sandun D{quote}Silva today"
    assert covered(text, KnownValues(people=("Sandun D'Silva",))) == [
        ("PERSON", f"Sandun D{quote}Silva")
    ]


@pytest.mark.parametrize("quote", QUOTES)
def test_a_curly_apostrophe_in_the_value_matches_a_straight_one_in_the_text(quote: str) -> None:
    kv = KnownValues(companies=(f"O{quote}Neil Traders",))
    assert covered("quote from O'Neil Traders", kv) == [("COMPANY", "O'Neil Traders")]


def test_a_one_word_name_with_an_apostrophe() -> None:
    kv = KnownValues(people=(f"D{QUOTES[0]}Silva",))
    assert covered("Hi D'Silva", kv) == [("PERSON", "D'Silva")]


# a company is also known without its legal suffix


@pytest.mark.parametrize(
    "company",
    [
        "Acme Lanka (Pvt) Ltd",
        "Acme Lanka (Pvt.) Ltd.",
        "Acme Lanka Pvt Ltd",
        "Acme Lanka Pvt. Ltd.",
        "Acme Lanka (Private) Limited",
        "Acme Lanka Private Limited",
        "Acme Lanka Limited",
        "Acme Lanka Ltd",
        "Acme Lanka PLC",
        "Acme Lanka, Inc.",
        "Acme Lanka Inc",
        "ACME LANKA (PVT) LTD",
    ],
)
def test_a_company_is_also_found_without_its_legal_suffix(company: str) -> None:
    text = "The acme lanka team wrote."
    assert covered(text, KnownValues(companies=(company,))) == [("COMPANY", "acme lanka")]


def test_the_full_company_name_is_still_found_whole() -> None:
    kv = KnownValues(companies=("Acme Lanka (Pvt) Ltd",))
    assert covered("by Acme Lanka (Pvt) Ltd, Colombo", kv) == [("COMPANY", "Acme Lanka (Pvt) Ltd")]


@pytest.mark.parametrize(
    ("company", "text", "short"),
    [
        ("Stafford Ltd", "Stafford staff", "Stafford"),  # one word of 8 letters
        ("Abcdef Ltd", "Abcdef staff", "Abcdef"),  # exactly 6 letters
        ("Abc Lanka Ltd", "Abc Lanka staff", "Abc Lanka"),  # two words
    ],
)
def test_a_short_name_is_used_when_it_has_two_words_or_six_letters(
    company: str, text: str, short: str
) -> None:
    assert covered(text, KnownValues(companies=(company,))) == [("COMPANY", short)]


@pytest.mark.parametrize("company", ["Abc Ltd", "Abcde Ltd", "Pvt Ltd"])
def test_a_short_one_word_name_is_not_used_without_its_suffix(company: str) -> None:
    name = company.split()[0]
    assert known.find(f"{name} staff and Pvt staff", KnownValues(companies=(company,))) == []


def test_only_a_company_loses_its_suffix() -> None:
    kv = KnownValues(people=("Nimal Perera Ltd",))
    assert known.find("Nimal Perera wrote", kv) == [Span(0, 12, "PERSON", 1)]  # a run of words


def test_a_name_with_the_suffix_in_the_middle_is_left_alone() -> None:
    kv = KnownValues(companies=("Ltd Services Lanka",))
    assert known.find("Ltd wrote", kv) == []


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


# the words of a multi-word person are known too


def test_each_word_of_a_known_person_is_masked_on_its_own() -> None:
    kv = KnownValues(people=("Nimal Perera",))
    text = "Hi Nimal, ask Perera. NIMAL PERERA wrote; nimal and perera did not."
    assert [t for _, t in covered(text, kv)] == ["Nimal", "Perera", "NIMAL PERERA"]


def test_the_whole_name_is_still_one_span() -> None:
    kv = KnownValues(people=("Nimal Perera",))
    assert known.find("Nimal Perera", kv) == [Span(0, 12, "PERSON", 1)]
    assert known.find("nimal perera", kv) == [Span(0, 12, "PERSON", 1)]


def test_a_name_stored_in_lower_case_is_found_capitalised_or_in_capitals() -> None:
    kv = KnownValues(people=("nimal perera",))
    assert [t for _, t in covered("Nimal, PERERA and perera", kv)] == ["Nimal", "PERERA", "perera"]


def test_words_of_fewer_than_three_letters_are_not_masked_on_their_own() -> None:
    kv = KnownValues(people=("Ng Lee Wong", "Mr Kasun"))
    assert [t for _, t in covered("Ng, Lee, Wong, Mr and Kasun", kv)] == ["Lee", "Wong", "Kasun"]


def test_name_particles_and_titles_are_not_masked_on_their_own() -> None:
    kv = KnownValues(people=("Ahmad bin Hassan", "Rico Dela Cruz", "Dr. Nimal van Perera"))
    text = "bin Dela van Dr Ahmad, Hassan Rico, Cruz Nimal, Perera"
    assert [t for _, t in covered(text, kv)] == [
        "Ahmad",
        "Hassan",
        "Rico",
        "Cruz",
        "Nimal",
        "Perera",
    ]
    assert covered("van Dr went", kv) == []  # a run needs a word that can stand alone


def test_punctuation_around_a_word_of_the_name_is_ignored() -> None:
    kv = KnownValues(people=("Perera, Nimal", "D'Silva Anne-Marie"))
    assert [t for _, t in covered("Perera wrote. Nimal, D'Silva and Anne-Marie", kv)] == [
        "Perera",
        "Nimal",
        "D'Silva",
        "Anne-Marie",
    ]


def test_a_hyphen_is_a_boundary_so_a_name_glued_to_a_neighbour_is_found() -> None:
    kv = KnownValues(people=("Kamal Fernando",), companies=("Teaberry Holdings Pvt Ltd",))
    text = "Kamal Fernando-HR, HR-Kamal Fernando, Perera-Kamal, Poya-Teaberry Holdings"
    assert [t for _, t in covered(text, kv)] == [
        "Kamal Fernando",
        "Kamal Fernando",
        "Kamal",
        "Teaberry Holdings",
    ]


def test_words_of_a_company_are_not_known_on_their_own() -> None:
    kv = KnownValues(companies=("Lakeview Apparel Pvt Ltd",))
    assert [t for _, t in covered("Lakeview and Apparel", kv)] == []


# spellings of a single word (final review I4)

LOWER_TOO = known.WordRules(lower_too=lambda w: w.lower() in {"karunaratne", "nimesha", "kasun"})
EVERYDAY = known.WordRules(everyday=lambda w: w.lower() in {"may", "mark", "grace", "will"})


def test_an_all_caps_name_is_found_capitalised_and_its_unknown_words_in_lower_case() -> None:
    kv = KnownValues(people=("TISSA KARUNARATNE",))
    text = "pls ask tissa. Thanks Tissa. Karunaratne approved; karunaratne too."
    found = [t for _, t in covered_with(text, kv, LOWER_TOO)]
    assert found == ["Tissa", "Karunaratne", "karunaratne"]


def test_a_one_word_name_with_no_vector_is_found_in_lower_case() -> None:
    assert covered_with("nimesha asked", KnownValues(people=("Nimesha",)), LOWER_TOO) == [
        ("PERSON", "nimesha")
    ]
    assert covered_with("TISSA and Tissa", KnownValues(people=("TISSA",)), LOWER_TOO) == [
        ("PERSON", "TISSA"),
        ("PERSON", "Tissa"),
    ]


@pytest.mark.parametrize("stored", ["kasun.perera", "kasun_perera", "Kasun.Perera"])
def test_a_one_token_name_joined_by_dots_or_underscores_is_read_as_words(stored: str) -> None:
    kv = KnownValues(people=(stored,))
    assert [t for _, t in covered_with("Hi Kasun, Perera here", kv)] == ["Kasun", "Perera"]


# rulings R-a: everyday words of a name, other contacts


def covered_with(
    text: str, kv: KnownValues, rules: known.WordRules | None = None
) -> list[tuple[str, str]]:
    spans = known.find(text, kv, rules or known.WordRules())
    return [(s.kind, text[s.start : s.end]) for s in spans]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("the salary for May is wrong", []),
        ("Mark the attendance", []),
        ("Hi May, the salary is wrong", ["May"]),
        ("Thanks, Grace", ["Grace"]),
        ("Ms May approved it", ["May"]),
        ("@Mark pls check", ["Mark"]),
        ("Rhea May wrote", ["Rhea May"]),
        ("May Ocampo wrote", ["May Ocampo"]),
        ("RHEA MAY OCAMPO wrote", ["RHEA MAY OCAMPO"]),
        ("Ocampo wrote", ["Ocampo"]),
    ],
)
def test_an_everyday_word_of_a_name_needs_a_greeting_a_title_or_the_rest_of_the_name(
    text: str, found: list[str]
) -> None:
    kv = KnownValues(people=("Rhea May Ocampo", "Jhun Mark Villanueva", "Mary Grace Santos"))
    assert [t for _, t in covered_with(text, kv, EVERYDAY)] == found


def test_two_or_more_words_of_a_name_are_one_span() -> None:
    kv = KnownValues(people=("Jhun Mark Villanueva",))
    assert covered_with("Mark Villanueva and Villanueva Jhun", kv, EVERYDAY) == [
        ("PERSON", "Mark Villanueva"),
        ("PERSON", "Villanueva Jhun"),
    ]


def test_a_run_of_name_words_keeps_the_case_rule_of_single_words() -> None:
    kv = KnownValues(people=("Mark Will",))
    assert covered_with("I will mark it", kv, EVERYDAY) == []


def test_other_contacts_are_found_by_their_full_name_only() -> None:
    kv = KnownValues(contacts=("Ana Cruz", "Kasun"))
    assert covered_with("Ana Cruz wrote. Thanks Ana, ask Cruz and Kasun", kv) == [
        ("PERSON", "Ana Cruz"),
        ("PERSON", "Kasun"),
    ]


def test_names_of_is_the_same_rule_at_another_layer() -> None:
    spans = known.names_of("Pradeep wrote, then Pradeep Kumara", ("Pradeep Kumara",), layer=4)
    assert [(s.layer, s.start, s.end) for s in spans] == [(4, 0, 7), (4, 20, 34)]
