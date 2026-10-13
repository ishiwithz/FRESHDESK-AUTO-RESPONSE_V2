"""Allow-list: terms that must never be masked (synthetic terms only)."""

import time
from pathlib import Path

import pytest

import kb_core.masking
from kb_core.masking.allowlist import ALLOWLIST_FILE, Allowlist, chunk_terms, file_terms
from kb_core.masking.engine import Span


def test_allowlist_covers_only_inside_a_term_occurrence() -> None:
    al = Allowlist.from_terms(["Grace Period", "Leave Balance"])
    t1 = "Set the Grace Period to 3"
    assert al.covers(t1, Span(8, 13, "PERSON", 4))  # "Grace" inside "Grace Period"
    t2 = "Grace approved it"
    assert not al.covers(t2, Span(0, 5, "PERSON", 4))  # a lone "Grace" is masked
    assert al.covers("leave balance", Span(0, 13, "PERSON", 4))  # case-insensitive equality


def test_a_span_must_lie_wholly_inside_the_occurrence() -> None:
    al = Allowlist.from_terms(["Grace Period"])
    text = "Set the Grace Period to 3"
    assert al.covers(text, Span(8, 20, "PERSON", 4))  # the whole term
    assert al.covers(text, Span(14, 20, "PERSON", 4))  # the last word
    assert not al.covers(text, Span(4, 13, "PERSON", 4))  # starts before the term
    assert not al.covers(text, Span(8, 23, "PERSON", 4))  # runs past the term


def test_the_term_must_match_in_full_not_just_its_first_word() -> None:
    al = Allowlist.from_terms(["Leave Balance"])
    assert not al.covers("Leave Request", Span(0, 5, "PERSON", 4))
    assert not al.covers("Leave", Span(0, 5, "PERSON", 4))


def test_terms_match_on_word_boundaries_only() -> None:
    al = Allowlist.from_terms(["Grace Period", "ESS"])
    assert not al.covers("Graceful Period", Span(0, 8, "PERSON", 4))
    assert not al.covers("Grace Periods", Span(0, 5, "PERSON", 4))
    assert not al.covers("the Grace Period2", Span(4, 9, "PERSON", 4))
    assert not al.covers("PRESS", Span(2, 5, "PERSON", 4))  # "ESS" inside a word
    assert al.covers("Open ESS now", Span(5, 8, "PERSON", 4))
    assert al.covers("(Grace Period)", Span(1, 6, "PERSON", 4))


def test_whitespace_in_the_text_is_flexible() -> None:
    al = Allowlist.from_terms(["Grace Period"])
    text = "Set the Grace \n  Period to 3"
    assert al.covers(text, Span(8, 13, "PERSON", 4))
    assert al.covers(text, Span(8, 23, "PERSON", 4))
    assert al.covers("Grace\u00a0Period", Span(0, 5, "PERSON", 4))
    assert not al.covers("GracePeriod", Span(0, 5, "PERSON", 4))


def test_any_word_of_a_long_term_is_covered() -> None:
    al = Allowlist.from_terms(["Employee Self Service Leave Request"])
    text = "Open the employee self service leave request screen"
    start = text.index("service")
    assert al.covers(text, Span(start, start + 7, "PERSON", 4))
    assert al.covers(text, Span(text.index("request"), text.index("request") + 7, "PERSON", 4))


def test_terms_with_punctuation_inside_match_literally() -> None:
    al = Allowlist.from_terms(["Pay-Slip (Monthly)", "e-Leave"])
    assert al.covers("See pay-slip (monthly) here", Span(4, 11, "PERSON", 4))
    assert not al.covers("See pay slip (monthly) here", Span(4, 7, "PERSON", 4))
    assert al.covers("Use e-Leave today", Span(4, 5, "PERSON", 4))
    assert al.covers("Use e-Leave today", Span(6, 11, "PERSON", 4))


def test_leading_and_trailing_punctuation_on_a_term_is_ignored() -> None:
    al = Allowlist.from_terms(["Pay Slip:", "(ESS)", "  Leave Balance.  "])
    assert al.covers("Open the Pay Slip now", Span(9, 12, "PERSON", 4))
    assert al.covers("Open ESS now", Span(5, 8, "PERSON", 4))
    assert al.covers("the leave balance", Span(4, 9, "PERSON", 4))
    assert len(al) == 3


def test_unicode_terms_are_case_insensitive() -> None:
    al = Allowlist.from_terms(["Zählung Übersicht"])
    assert al.covers("die zählung übersicht", Span(4, 10, "PERSON", 4))
    assert al.covers("ZÄHLUNG ÜBERSICHT", Span(0, 7, "PERSON", 4))


def test_length_counts_distinct_terms() -> None:
    al = Allowlist.from_terms(
        ["Grace Period", "grace  period", "GRACE PERIOD", "ESS", "", "  ", ":"]
    )
    assert len(al) == 2


def test_an_empty_allowlist_covers_nothing() -> None:
    al = Allowlist.from_terms([])
    assert len(al) == 0
    assert not al.covers("anything", Span(0, 8, "PERSON", 4))


def test_an_empty_span_is_never_covered() -> None:
    al = Allowlist.from_terms(["Grace Period"])
    assert not al.covers("Grace Period", Span(3, 3, "PERSON", 4))


def test_a_span_at_the_very_end_of_the_text() -> None:
    al = Allowlist.from_terms(["Grace Period"])
    assert al.covers("the Grace Period", Span(10, 16, "PERSON", 4))


def test_terms_sharing_a_first_word_are_all_tried() -> None:
    al = Allowlist.from_terms(["Leave", "Leave Balance", "Leave Request Form"])
    text = "open Leave Request Form now"
    assert al.covers(text, Span(11, 18, "PERSON", 4))  # "Request" via the longest term
    assert not al.covers("open Leave Reports now", Span(11, 18, "PERSON", 4))


def test_many_terms_stay_cheap() -> None:
    terms = [f"Module{i} Screen{i} Field" for i in range(20_000)]
    text = "Please open the Module19999 Screen19999 Field and ask Grace about Module7 here"
    start = time.perf_counter()
    al = Allowlist.from_terms(terms)
    for _ in range(300):
        assert al.covers(text, Span(16, 27, "PERSON", 4))
        assert not al.covers(text, Span(54, 59, "PERSON", 4))
        assert not al.covers(text, Span(66, 73, "PERSON", 4))
    assert len(al) == 20_000
    assert time.perf_counter() - start < 3.0


def test_many_terms_sharing_a_first_word_stay_cheap() -> None:
    terms = [f"Employee {'Leave' if i % 2 else 'Pay'}{i} Form" for i in range(2_000)]
    al = Allowlist.from_terms(terms)
    start = time.perf_counter()
    for _ in range(20):
        assert not al.covers("ask the Employee Nothing today", Span(8, 16, "PERSON", 4))
        assert al.covers("the Employee Pay1998 Form", Span(4, 12, "PERSON", 4))
    assert time.perf_counter() - start < 3.0


def test_allowlist_file_ships_inside_the_masking_package() -> None:
    assert Path(kb_core.masking.__file__).parent / "allowlist.txt" == ALLOWLIST_FILE
    assert ALLOWLIST_FILE.is_file()


def test_allowlist_file_holds_the_seed_terms() -> None:
    terms = file_terms()
    assert terms[:6] == ["PeoplesHR", "HRM", "HBS", "Freshdesk", "ESS", "SSHR"]
    assert not any(t.startswith("#") or not t.strip() for t in terms)
    assert Allowlist.from_terms(terms).covers("Log in to PeoplesHR", Span(10, 19, "PERSON", 4))


def test_allowlist_file_is_plain_lf_text() -> None:
    raw = ALLOWLIST_FILE.read_bytes()
    assert b"\r" not in raw
    raw.decode("utf-8")


def test_file_terms_skips_comments_and_blank_lines(tmp_path: Path) -> None:
    f = tmp_path / "terms.txt"
    f.write_text(
        "# header\n\nLeave Balance\n   \n  # indented comment\n  Pay Slip  \nC# Guide\n",
        encoding="utf-8",
    )
    assert file_terms(f) == ["Leave Balance", "Pay Slip", "C# Guide"]


def test_file_terms_tolerates_a_bom_and_crlf(tmp_path: Path) -> None:
    f = tmp_path / "terms.txt"
    f.write_bytes(b"\xef\xbb\xbf# header\r\nLeave Balance\r\nPay Slip\r\n")
    assert file_terms(f) == ["Leave Balance", "Pay Slip"]


def test_file_terms_of_an_empty_file(tmp_path: Path) -> None:
    f = tmp_path / "terms.txt"
    f.write_text("", encoding="utf-8")
    assert file_terms(f) == []


def test_chunk_terms_take_heading_parts_without_root_or_section_number() -> None:
    terms = chunk_terms("PeoplesHR > Absence > 8.1 Leave Entry > 8.1.2. Half Day", "")
    assert terms == ["Absence", "Leave Entry", "Half Day"]
    assert chunk_terms(None, "") == [] and chunk_terms("PeoplesHR", "") == []


def test_chunk_terms_take_short_bold_runs() -> None:
    content = "Choose **Leave Type**, then **Reason:** and **Start Date**. Not ** this ** one."
    assert chunk_terms(None, content) == ["Leave Type", "Reason", "Start Date"]


def test_chunk_terms_keep_six_word_bold_runs_and_drop_longer_ones() -> None:
    six = "one two three four five six"
    assert chunk_terms(None, f"**{six}** and **{six} seven**") == [six]


def test_chunk_terms_drop_terms_a_span_could_hide_inside() -> None:
    content = "**ID** **A4** **2026** **8.1** **--** **Pay**"
    assert chunk_terms("PeoplesHR > 8.1 > 12 Payroll", content) == ["Payroll", "Pay"]


def _trim(al: Allowlist, text: str, start: int, end: int) -> list[str]:
    return [text[s.start : s.end] for s in al.trim(text, Span(start, end, "PERSON", 4))]


def test_trim_leaves_a_span_without_a_term_alone() -> None:
    al = Allowlist.from_terms(["Leave Balance"])
    assert _trim(al, "Kasun Perera wrote", 0, 12) == ["Kasun Perera"]
    assert al.trim("Kasun", Span(0, 5, "PERSON", 4)) == [Span(0, 5, "PERSON", 4)]


def test_trim_cuts_the_term_out_of_a_span() -> None:
    al = Allowlist.from_terms(["Leave Balance"])
    text = "My Leave Balance shows zero; Kasun Leave Balance Perera"
    assert _trim(al, text, 0, 16) == ["My "]
    assert _trim(al, text, 29, 55) == ["Kasun ", " Perera"]
    assert _trim(al, text, 3, 16) == []  # the whole span is the term


def test_trim_sees_a_term_that_starts_before_or_ends_after_the_span() -> None:
    al = Allowlist.from_terms(["Grace Period Rules"])
    text = "Read Grace Period Rules now"
    assert _trim(al, text, 5, 24) == []  # inside the term occurrence
    text = "Kasun Grace Period Rules"
    assert _trim(al, text, 0, 17) == ["Kasun "]  # the span ends inside the term


def test_trim_keeps_the_kind_and_layer() -> None:
    al = Allowlist.from_terms(["Leave Balance"])
    assert al.trim("Kasun Leave Balance", Span(0, 19, "PERSON", 4)) == [Span(0, 6, "PERSON", 4)]


def test_an_empty_allowlist_trims_nothing() -> None:
    assert Allowlist.from_terms([]).trim("Kasun", Span(0, 5, "PERSON", 4)) == [
        Span(0, 5, "PERSON", 4)
    ]


# a single-word guide term never exempts or cuts a name (rulings R-c)

GUIDE = Allowlist.from_terms(["Payslip"], ["Mark", "May", "Pass Mark", "Payslip"])


def test_a_single_word_guide_term_covers_a_one_word_name_span_of_the_name_layer_only() -> None:
    # final re-review NB-1: a product word the name layer took ("Nopay") is the guides' word,
    # unless it is a word of a name this session knows; a known value (layer 1) never yields
    text = "Hi Mark, the Pass Mark is 40"
    assert GUIDE.covers(text, Span(3, 7, "PERSON", 4))
    assert not GUIDE.covers(text, Span(3, 7, "PERSON", 4), names=frozenset({"mark"}))
    assert not GUIDE.covers(text, Span(3, 7, "PERSON", 1))
    assert not GUIDE.covers(text, Span(3, 7, "COMPANY", 1))
    assert GUIDE.covers(text, Span(18, 22, "PERSON", 1))  # inside "Pass Mark"
    assert not GUIDE.covers("Mark Villanueva", Span(0, 15, "PERSON", 4))


def test_a_single_word_guide_term_still_covers_other_kinds() -> None:
    assert GUIDE.covers("Mark", Span(0, 4, "NUMBER", 5))


def test_a_hand_kept_single_word_term_covers_a_name_even_if_a_guide_has_it_too() -> None:
    assert GUIDE.covers("the Payslip fails", Span(4, 11, "PERSON", 4))


def test_a_single_word_guide_term_never_cuts_a_name() -> None:
    text = "Jhun Mark Villanueva and Rhea May Ocampo"
    assert GUIDE.trim(text, Span(0, 20, "PERSON", 4)) == [Span(0, 20, "PERSON", 4)]
    assert GUIDE.trim(text, Span(25, 40, "PERSON", 4)) == [Span(25, 40, "PERSON", 4)]


PRODUCT = Allowlist.from_terms([], ["Nopay", "Shortleave", "Mark"])


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Kasun Wickramage Nopay", "Kasun Wickramage"),
        ("Shortleave Kasun Nopay", "Kasun"),
        ("Kasun Nopay Shortleave", "Kasun"),
    ],
)
def test_a_single_word_guide_term_is_cut_from_the_edges_of_a_name(text: str, kept: str) -> None:
    start = text.index(kept)
    assert PRODUCT.trim(text, Span(0, len(text), "PERSON", 4)) == [
        Span(start, start + len(kept), "PERSON", 4)
    ]


@pytest.mark.parametrize("text", ["Jhun Mark", "Mark Silva", "Grace Wickramasinghe", "Rose Joy"])
def test_an_everyday_given_name_is_not_cut_from_the_edge_of_a_longer_name(text: str) -> None:
    allowlist = Allowlist.from_terms([], ["Mark", "Grace", "Rose", "Joy"])
    span = Span(0, len(text), "PERSON", 4)
    assert allowlist.trim(text, span) == [span]


def test_a_word_of_a_name_of_the_session_is_not_cut_from_the_edge() -> None:
    text = "Jhun Mark"
    span = Span(0, 9, "PERSON", 4)
    assert PRODUCT.trim(text, span, names=frozenset({"mark"})) == [span]


def test_a_multi_word_guide_term_still_cuts_a_name() -> None:
    text = "Kasun Pass Mark"
    assert GUIDE.trim(text, Span(0, 15, "PERSON", 4)) == [Span(0, 6, "PERSON", 4)]


def test_both_sources_count_once() -> None:
    assert len(GUIDE) == 4
