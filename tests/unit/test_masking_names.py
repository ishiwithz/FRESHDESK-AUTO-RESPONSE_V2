"""Layer 4: names. Presidio + spaCy `en_core_web_lg`, plus a salutation rule. Synthetic names only.

The salutation rule needs no model, so its cases run through `names.salutations` and do not depend
on what spaCy happens to predict. Only the cases that go through `names.find` do.
"""

import logging
import subprocess
import sys
from pathlib import Path

import pytest

from kb_core.masking import names
from kb_core.masking.allowlist import Allowlist
from kb_core.masking.engine import Span
from kb_core.masking.types import MaskingUnavailableError

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.usefixtures("name_analyzer")


def rule(text: str) -> list[str]:
    return [text[s.start : s.end] for s in names.salutations(text)]


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Hi Kasun,\nI cannot apply leave.", "Kasun"),
        ("Dear Dilani Fernando,", "Dilani Fernando"),
        ("Thanks,\nRuwan", "Ruwan"),
        ("The request was approved by John Smith yesterday.", "John Smith"),
        ("Maria Santos submitted the claim.", "Maria Santos"),
    ],
)
def test_names_found(text: str, name: str) -> None:
    assert any(text[s.start : s.end] == name for s in names.find(text))


def test_names_ignore_plain_product_text() -> None:
    assert names.find("Leave entry screen shows the balance as zero.") == []


def test_spans_are_person_spans_of_layer_four() -> None:
    spans = names.find("Hi Kasun,\nplease help.")
    assert spans
    assert all(s.kind == "PERSON" and s.layer == 4 for s in spans)


def test_the_same_name_from_both_detectors_is_one_span() -> None:
    assert names.find("Dear Dilani Fernando,") == [Span(5, 20, "PERSON", 4)]


def test_spans_are_sorted() -> None:
    text = "Hi Kasun,\nMaria Santos asked.\nThanks,\nRuwan"
    starts = [s.start for s in names.find(text)]
    assert starts == sorted(starts)
    assert len(starts) >= 3


def test_empty_text_has_no_names() -> None:
    assert names.find("") == []
    assert names.find("  \n ") == []


# salutation rule: a greeting or a closing, then 1-3 capitalised words


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Hi Kasun,\nI cannot apply leave.", "Kasun"),
        ("hello Kasun, my login fails", "Kasun"),
        ("HELLO Kasun, my login fails", "Kasun"),
        ("Hello Anne-Marie Perera, my login fails", "Anne-Marie Perera"),
        ("Dear Sandun D'Silva,", "Sandun D'Silva"),
        ("Dear Sandun D\u2019Silva,", "Sandun D\u2019Silva"),
        ("Dear Dilani Fernando,", "Dilani Fernando"),
        ("Dear Ñandú Peña,", "Ñandú Peña"),
        ("Attn: Nadeesha Wijesinghe\nPlease check", "Nadeesha Wijesinghe"),
        ("Attn:Nadeesha\nPlease check", "Nadeesha"),
        ("Hi Chamara de Silva Kumara, thanks", "Chamara"),
        ("Hi\u00a0Chamara,\nthanks", "Chamara"),
        ("Hi Kasun I need help with leave", "Kasun"),
        ("(forwarded) Dear Kasun, see below", "Kasun"),
        ("Thanks Kasun, it works now", "Kasun"),
        ("Thank you Sanduni. Yes, that is right.", "Sanduni"),
        ("Thank You Dilani Fernando for the help", "Dilani Fernando"),
        ("It works. Thanks Ishara, and please keep it open", "Ishara"),
        ("THANKS Kasun", "Kasun"),
        ("Thank\u00a0you\u00a0Kasun", "Kasun"),
        ("Hello All, it works. Thanks Ishara, bye", "Ishara"),
        ("Thanks Kasun Please find attached", "Kasun"),
        ("Thank you Dilani Fernando For the help", "Dilani Fernando"),
    ],
)
def test_greeting_names(text: str, name: str) -> None:
    assert rule(text) == [name]


@pytest.mark.parametrize(
    "closing",
    [
        "Regards,",
        "Thanks,",
        "Thank you,",
        "Best regards,",
        "best REGARDS,",
        "Thank You, ",
        "  Thanks,",
    ],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_signature_names(closing: str, newline: str) -> None:
    text = f"The report is blank.{newline}{closing}{newline}Ruwan Silva{newline}HR Officer"
    assert rule(text) == ["Ruwan Silva"]


def test_a_name_on_the_line_after_a_closing_may_be_indented() -> None:
    assert rule("Thanks,\n   Ruwan") == ["Ruwan"]


# the region's sign-offs (final review I2): comma optional, one blank line allowed

CLOSINGS = [
    "Thanks & Regards,",
    "Thanks and Regards,",
    "Thanks & Best Regards,",
    "Kind regards,",
    "Warm Regards,",
    "Best Regards",
    "Best regards,",
    "Best,",
    "Cheers,",
    "Sincerely,",
    "Yours sincerely,",
    "Yours faithfully",
    "Yours truly,",
    "BR,",
    "Rgds,",
    "Regds,",
    "B.Rgds,",
    "Regards",
    "Thanks",
    "Thank you.",
    "Many thanks,",
]


@pytest.mark.parametrize("closing", CLOSINGS)
@pytest.mark.parametrize("gap", ["\n", "\n\n", "\r\n\r\n"])
def test_the_regions_sign_offs_are_closings(closing: str, gap: str) -> None:
    text = f"The report is blank.\n{closing}{gap}Nimesh Fernando\nHR Officer"
    assert rule(text) == ["Nimesh Fernando"]


@pytest.mark.parametrize(
    "text",
    [
        "Regards,\nHR Manager",
        "Thanks,\nPayroll Team",
        "Best Regards\nSenior HR Executive",
        "Kind regards,\nHR Team",
    ],
)
def test_a_closing_over_a_title_or_a_team_has_no_name(text: str) -> None:
    assert rule(text) == []


# a closing with no comma, or a blank line after it, takes only a name that ends its line, and
# never a stop, greeting or closing word (final re-review NB-4)


@pytest.mark.parametrize(
    "text",
    [
        "Thanks.\n\nCould you also check the leave balance?",
        "Thanks!\n\nWe tried again today and it failed.",
        "Thanks\n\nAlso Payroll Report shows nothing.",
        "Regards\n\nLeave Entry is still blank.",
        "Best\n\nIs there any update on this?",
        "Cheers\nSalary Advance is missing",
        "Thank you\n\nKindly Approve the request.",
        "Thanks.\n\nAttendance Sync failed again.",
        "Thanks a lot.\n\nMonday Morning the report failed.",
        "Please check.\nThanks\n\nOn Mon, 6 Oct 2026 at 10:15, Kasun Wickramage wrote:\n> Hi team",
        "Thanks\n\nSent from my iPhone",
        "Thanks.\n\nThe Nopay report still shows the old value.",
        "Regards\nHR Department\nAcme Lanka",
        "Best Regards\n\nFrom: Kasun Wickramage\nSent: Monday",
        "Thank you!\n\nAttendance Sync is fixed now. Attendance Sync works.",
        "Cheers\n\nMonday Payroll Run failed again.",
        "Thanks,\nThe report is fine now.",
        "Regards,\nMonday Payroll",
    ],
)
def test_a_closing_does_not_take_the_next_paragraph(text: str) -> None:
    assert list(names._closing_names(text)) == []


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Regards,\nKasun Perera, HR", "Kasun Perera"),
        ("Best Regards\nRuwan Kumara", "Ruwan Kumara"),
        ("Thanks\n\nNimesh Fernando\nHR Officer", "Nimesh Fernando"),
        ("Regards,\n\nPradeep Kumara", "Pradeep Kumara"),
        ("Thank you.\nHiruni Abeykoon  ", "Hiruni Abeykoon"),
    ],
)
def test_a_signed_closing_still_gives_its_name(text: str, name: str) -> None:
    assert [text[s.start : s.end] for s in names._closing_names(text)] == [name]


# a name after a label (final review M3)


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Name: KAMANI SENEVIRATNE", "KAMANI SENEVIRATNE"),
        ("EMPLOYEE: TISSA KARUNARATNE\nDOB: 12/05/1990", "TISSA KARUNARATNE"),
        ("Employee Name: Ruwan Kumara", "Ruwan Kumara"),
        ("Requester: CHATHURA SILVA", "CHATHURA SILVA"),
        ("employee name:W. M. Herath", "W. M. Herath"),
        ("Full Name: Ruwan Kumara Bandara", "Ruwan Kumara Bandara"),
    ],
)
def test_a_name_after_a_label(text: str, name: str) -> None:
    assert rule(text) == [name]


@pytest.mark.parametrize(
    "text",
    ["Shift Name: Morning Shift", "File Name: Payslip March", "Name: n/a", "Employee: 1045"],
)
def test_a_label_that_names_no_person(text: str) -> None:
    assert rule(text) == []


# the label rule with text before the label, and a name that stops before product words
# (final re-review, M3 gap)


@pytest.mark.parametrize(
    ("text", "name"),
    [
        (".Payslip EMPLOYEE: TISSA KARUNARATNE", "TISSA KARUNARATNE"),
        ("Please update Employee Name: NIMAL KODITUWAKKU today", "NIMAL KODITUWAKKU"),
        ("Payslip of Requester: Kasun Perera", "Kasun Perera"),
        ("EMPLOYEE: TISSA KARUNARATNE Net Pay 85,000", "TISSA KARUNARATNE"),
        ("Name: Kasun Perera Basic Salary", "Kasun Perera"),
        ("Employee: Kasun Annual Leave 14.5 days", "Kasun"),
        ("Name: Kasun, Perera", "Kasun"),
    ],
)
def test_a_label_name_with_text_around_it(text: str, name: str) -> None:
    assert rule(text) == [name]


def test_a_label_name_stops_before_an_allow_listed_term() -> None:
    text = "Employee: Kasun Leave Entry"
    terms = Allowlist.from_terms(["Leave Entry"])
    assert [text[s.start : s.end] for s in names.salutations(text, terms)] == ["Kasun"]


@pytest.mark.parametrize(
    "text",
    [
        "Thanks In Advance-EMPLOYEE: TISSA KARUNARATNE, 077",
        "OT Hours-EMPLOYEE: TISSA KARUNARATNE ",
        "Payslip/Employee Name: TISSA KARUNARATNE",
    ],
)
def test_a_label_glued_to_the_text_before_it(text: str) -> None:
    assert rule(text) == ["TISSA KARUNARATNE"]


@pytest.mark.parametrize(
    "text", ["Payslip Shift Name: Morning Shift", "Company Name: Acme", "File-Name: Payslip"]
)
def test_a_bare_name_label_after_a_word_names_no_person(text: str) -> None:
    assert rule(text) == []


# no name runs over a line break (final review I1)


def test_a_model_name_is_cut_at_a_line_break_and_a_title_line_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "Regards,\nDilani Jayawardena\nSenior HR Executive"
    start = text.index("Dilani")
    model_says(monkeypatch, (start, text.index("HR Executive") - 1))  # "...Jayawardena\nSenior"
    spans = names.find(text)
    assert [text[s.start : s.end] for s in spans] == ["Dilani Jayawardena"]


def test_a_name_that_goes_on_to_the_next_line_keeps_both_pieces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "Approved by Kasun\nPerera\nyesterday"
    model_says(monkeypatch, (12, 24))  # "Kasun\nPerera"
    assert [text[s.start : s.end] for s in names.find(text)] == ["Kasun", "Perera"]


def test_a_model_name_is_cut_at_a_tab_or_a_pipe(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "1045\tPradeep Kumara\tSenior Executive"
    model_says(monkeypatch, (5, 27))
    assert [text[s.start : s.end] for s in names.find(text)] == ["Pradeep Kumara"]


def test_no_name_span_of_the_real_model_crosses_a_line_break() -> None:
    text = "Leave report is blank.\n\nRegards,\nDilani Jayawardena\nPayroll Officer\nAcme Group"
    assert all("\n" not in text[s.start : s.end] for s in names.find(text))


# product words and labels the name layer must leave alone (final review M2)


@pytest.mark.parametrize(
    "text",
    [
        "System.NullReferenceException at LeaveApply",
        "SqlException in PayrollRun",
        "ParseError when the file is read",
    ],
)
def test_the_backstop_skips_code_identifiers(text: str) -> None:
    assert names.unknown_words(text) == []


@pytest.mark.parametrize(
    ("text", "surnames"),
    [
        ("DeZoysa approved the leave.", ["DeZoysa"]),
        ("The payslip of Nirosha DeAlwis is wrong.", ["DeAlwis"]),
        ("cc: DeZoysa, DeAlwis", ["DeZoysa", "DeAlwis"]),
    ],
)
def test_the_backstop_takes_surnames_with_a_capital_after_a_prefix(
    text: str, surnames: list[str]
) -> None:
    # final re-review NB-6: De, Di, Da, Dos, La, Le, Mc, Mac, Van are surname prefixes
    found = " ".join(text[s.start : s.end] for s in names.unknown_words(text))
    assert [s for s in surnames if s not in found] == []


@pytest.mark.parametrize("word", ["DeZoysa", "DaSilva", "McAllister", "MacDonald", "VanDort"])
def test_a_prefixed_surname_is_no_code_identifier(word: str) -> None:
    assert not names._is_code_word(word)


@pytest.mark.parametrize("word", ["LeaveApply", "SqlException", "ParseError", "DataGrid"])
def test_identifiers_stay_code_identifiers(word: str) -> None:
    assert names._is_code_word(word)


def test_labels_are_not_names() -> None:
    text = "NIC: 901234567V Tel: 0771234567 Mobile: 0771234568"
    found = [text[s.start : s.end] for s in names.find(text)]
    assert not any(w in f for f in found for w in ("NIC", "Tel", "Mobile"))


# everyday English words that are also given names (rulings R-a, final re-review Deviation 1)


@pytest.mark.parametrize(
    "word", ["May", "Mark", "Grace", "Will", "Hope", "June", "Joy", "Faith", "Star", "april", "ART"]
)
def test_everyday_words_on_the_hand_kept_list(word: str) -> None:
    assert names.is_everyday_name(word)


@pytest.mark.parametrize(
    "word",
    # regional given names and surnames that the model's English lexicon also lists
    ["Kasun", "Perera", "Nimal", "Pradeep", "Karunaratne", "Silva", "Dias", "Costa", "Pinto",
     "Islam", "Saman", "Maria", "Santos", "Rhea", "Lakshmi", "Khan", "Sari"],
)  # fmt: skip
def test_names_that_are_not_everyday_words(word: str) -> None:
    assert not names.is_everyday_name(word)


def test_the_everyday_list_is_short_and_one_word_per_line() -> None:
    words = names.everyday_names()
    assert 20 <= len(words) <= 40
    assert all(w.isalpha() and w == w.casefold() for w in words)


def test_a_greeting_name_has_at_most_three_words() -> None:
    assert rule("Dear Anne Marie Louise Perera, hello") == ["Anne Marie Louise"]


def test_a_signature_name_stays_on_its_line() -> None:
    assert rule("Thanks,\nRuwan\nSilva Corp") == ["Ruwan"]


def test_a_greeting_name_stays_on_its_line() -> None:
    assert rule("Hi Kasun\nPerera is away") == ["Kasun"]


def test_both_rules_can_fire_in_one_text() -> None:
    assert rule("Hi Kasun,\nthe report is blank.\nRegards,\nRuwan") == ["Kasun", "Ruwan"]


@pytest.mark.parametrize(
    "text",
    [
        "Hi, the leave screen is blank.",
        "hi there, the leave screen is blank.",
        "Machi Kasun is not a greeting",
        "Thanks, the leave screen is fixed now",
        "Thanks for the quick reply,\nthe screen is fixed",
        "Regards, ",
        "Regards,\nthe team",
        "Regards,\n\n\nRuwan",  # two blank lines: no longer a signature
        "Hello 12345",
        "Hello I am stuck",
        "Thank you very much.",
        "Attn: please check",
    ],
)
def test_the_rule_needs_a_capitalised_name_in_the_right_place(text: str) -> None:
    assert rule(text) == []


def test_salutation_spans_are_person_spans_of_layer_four() -> None:
    assert names.salutations("Hi Kasun,") == [Span(3, 8, "PERSON", 4)]


# words that follow a greeting or a closing but are not people

NOT_PEOPLE = [
    "Dear Team,",
    "Hi All,",
    "Hi ALL,",
    "Dear Sir/Madam,",
    "Dear Sir or Madam,",
    "Dear Sir,",
    "Dear Madam,",
    "Hello Support Team,",
    "Hi there,",
    "Hi There,",
    "Hello Everyone,",
    "Hi Colleagues,",
    "Dear Customer,",
    "Dear HR,",
    "Attn: Admin\nPlease check the report",
    "Thanks,\nHR Team",
    "Regards,\nSupport",
    "Best regards,\nAdmin Team",
    "To Whom It May Concern,\nI cannot apply leave.",
    "Dear to whom it may concern,\nI cannot apply leave.",
    "Thanks Team,",
    "Thank you All,",
    "Thank You Everyone for the help",
    "Thanks Sir, it works",
    "Thanks Again, it works",
    "Thank You Very Much.",
    "Thanks And Regards,",
    "Thank you Support for the quick reply",
    "Thanks In Advance",
    "Thanks For the update",
    "Thank You For Your Help",
    "Thanks Please find attached the report",
    "Thanks A lot",
    "Thank You So Much",
    "Thanks For Your Reply",
    "Thank you Kind regards",
]


@pytest.mark.parametrize("text", NOT_PEOPLE)
def test_the_rule_ignores_words_that_are_not_names(text: str) -> None:
    assert rule(text) == []


@pytest.mark.parametrize("text", NOT_PEOPLE)
def test_names_find_ignores_words_that_are_not_names(text: str) -> None:
    assert names.find(text) == []


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Hi Kasun,", "Kasun"),
        ("Dear Dilani Fernando,", "Dilani Fernando"),
        ("Thanks,\nRuwan", "Ruwan"),
        ("Hi Allan,", "Allan"),
        ("Dear Teresa Silva,", "Teresa Silva"),
        ("Hi May,", "May"),
    ],
)
def test_real_names_next_to_the_ignored_words_are_still_names(text: str, name: str) -> None:
    assert [text[s.start : s.end] for s in names.salutations(text)] == [name]
    assert any(text[s.start : s.end] == name for s in names.find(text))


def test_a_stop_word_inside_a_longer_text_does_not_hide_the_names_around_it() -> None:
    text = "Hi Team,\nKasun Perera cannot apply leave.\nThanks,\nRuwan"
    found_text = [text[s.start : s.end] for s in names.find(text)]
    assert "Ruwan" in found_text
    assert not any("Team" in t for t in found_text)


def model_says(monkeypatch: pytest.MonkeyPatch, *ranges: tuple[int, int]) -> None:
    """Make the model report these (start, end) ranges as PERSON, whatever the text."""

    class Hit:
        def __init__(self, start: int, end: int) -> None:
            self.start, self.end = start, end

    class FakeAnalyzer:
        def analyze(self, **_: object) -> list[Hit]:
            return [Hit(*r) for r in ranges]

    monkeypatch.setattr(names, "analyzer", lambda: FakeAnalyzer())
    monkeypatch.setattr(
        names, "unknown_words", lambda text, terms=None: []
    )  # the backstop needs the real model


def test_a_model_span_of_only_stop_words_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    model_says(monkeypatch, (0, 9), (11, 17))  # "Sir/Madam" and "Nimala"
    assert names.find("Sir/Madam, Nimala wrote") == [Span(11, 17, "PERSON", 4)]


@pytest.mark.parametrize("word", ["Sent", "Subject", "Cc", "Date"])
def test_a_mail_header_word_is_not_a_name(monkeypatch: pytest.MonkeyPatch, word: str) -> None:
    text = f"{word}: Monday"
    model_says(monkeypatch, (0, len(word)))
    assert names.find(text) == []


def test_a_model_span_inside_to_whom_it_may_concern_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_says(monkeypatch, (3, 22), (24, 30))  # "Whom It May Concern" and "Nimala"
    assert names.find("To Whom It May Concern, Nimala wrote") == [Span(24, 30, "PERSON", 4)]


def test_a_model_span_with_a_real_name_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    model_says(monkeypatch, (12, 24))  # "Kasun Perera"
    assert names.find("Hi All, and Kasun Perera") == [Span(12, 24, "PERSON", 4)]


# the analyzer


def test_the_analyzer_is_built_once() -> None:
    assert names.analyzer() is names.analyzer()


def test_a_missing_model_is_an_error_not_a_download(monkeypatch: pytest.MonkeyPatch) -> None:
    import spacy.util

    monkeypatch.setattr(spacy.util, "is_package", lambda name: False)
    with pytest.raises(MaskingUnavailableError, match="en_core_web_lg"):
        names.analyzer.__wrapped__()


def test_a_fresh_process_prints_nothing_while_it_loads_presidio() -> None:
    """Presidio logs at import time, so the level must be set before the import (info is on)."""
    code = (
        "import logging, sys\n"
        "logging.basicConfig(level=logging.INFO)\n"
        "from kb_core.masking import names\n"
        "assert 'presidio_analyzer' not in sys.modules\n"
        "names.analyzer()\n"
        "assert 'presidio_analyzer' in sys.modules\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert (done.stdout, done.stderr) == ("", "")


def test_presidio_logging_is_turned_down() -> None:
    assert logging.getLogger("presidio-analyzer").level == logging.ERROR


def test_finding_names_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        names.find("Dear Dilani Fernando, Maria Santos approved it.")
    assert "Dilani" not in caplog.text
    assert "Santos" not in caplog.text
    assert [r for r in caplog.records if r.name.startswith("presidio")] == []


def test_names_two_detectors_see_differently_become_one_span() -> None:
    # The salutation rule takes "Dilani Fernando"; the backstop takes "Dilani" alone.
    assert names.find("Dear Dilani Fernando,") == [Span(5, 20, "PERSON", 4)]
    assert names.find("Hello Thusitha Hettiarachchi\nThanks") == [Span(6, 28, "PERSON", 4)]


# the rest of a name the model left out


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Please ask Mary Grace Santos and Rhea May Ocampo.", "Rhea May Ocampo"),
        ("Please ask Rhea May Ocampo to approve it.", "Rhea May Ocampo"),
    ],
)
def test_a_name_grows_over_the_rest_of_it(text: str, name: str) -> None:
    assert name in [text[s.start : s.end] for s in names.find(text)]


@pytest.mark.parametrize(
    "text",
    [
        "Kasun from Colombo asked",
        "Approved by Kasun Monday morning",
        "Ask Kasun Leave Balance first",
        "Hi Kasun Please check",
        "Kasun\tPerera wrote",
        "Kasun, Perera wrote",
        "Kasun OTP failed",
    ],
)
def test_a_name_does_not_grow_over_words_cells_or_punctuation(text: str) -> None:
    start = text.index("Kasun")
    span = Span(start, start + 5, "PERSON", 4)
    assert names._extended(text, span) == span


# product words of the guides never become part of a name (final re-review NB-7, NB-1)

PRODUCT_TERMS = Allowlist.from_terms(["Leave Balance"], ["Nopay", "Shortleave"])


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Kasun Wickramage Nopay is wrong.", "Kasun Wickramage"),
        ("Ask Rhea May Shortleave now", "Rhea"),
        ("Ask Kasun Leave Balance first", "Kasun"),
    ],
)
def test_a_name_does_not_grow_over_an_allow_listed_word(text: str, name: str) -> None:
    start = text.index(name)
    span = Span(start, start + len(name), "PERSON", 4)
    assert names._extended(text, span, PRODUCT_TERMS) == span


def test_the_backstop_does_not_take_an_allow_listed_word() -> None:
    text = "The Nopay of Wickramage Shortleave is wrong."
    found = [text[s.start : s.end] for s in names.unknown_words(text, PRODUCT_TERMS)]
    assert found == ["Wickramage"]


# what a learned name may hold (final re-review NB-5)


@pytest.mark.parametrize("word", ["Pradeep", "KUMARASIRI", "D'Silva", "Anne-Marie", "A.", "Nimal"])
def test_words_that_can_be_learned_as_a_name(word: str) -> None:
    assert names.is_name_word(word)


@pytest.mark.parametrize(
    "word",
    ["@Pradeep", "pls", "The", "OT", "HR", "Monday", "Regards", "Thanks", "Cheers", "Best",
     "Senior", "Manager", "Hi", "Dear", "Team", "x_1", "Leave2", "#123", "Payroll/Run"],
)  # fmt: skip
def test_words_that_are_never_learned_as_a_name(word: str) -> None:
    assert not names.is_name_word(word)


# fresh final review of the second fix round: a signature with more on its line, or starting
# with an everyday given name (I-1); a guide term in the middle of a label name (I-5)


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Please check.\nRegards\n\nDinesh Pinto / HR", "Dinesh Pinto"),
        ("Please check.\nBest regards\nIshara Costa, Payroll Officer", "Ishara Costa"),
        ("Please check.\nThanks!\nRuwan Costa | Acme Lanka", "Ruwan Costa"),
        ("Please check.\nThanks.\nSaman Islam Tel 0771234567", "Saman Islam"),
        ("Please check.\nRegards\nDinesh Pinto - HR Executive", "Dinesh Pinto"),
        ("Please check.\nCheers\nNuwan Dias (HR)", "Nuwan Dias"),
        ("Please check.\nThanks\nNuwan Dias\text 204", "Nuwan Dias"),
        ("Please check.\nRegards\n\nNuwan Dias 077 123 4567", "Nuwan Dias"),
    ],
)
def test_a_closing_name_with_more_on_its_line(text: str, name: str) -> None:
    assert [text[s.start : s.end] for s in names._closing_names(text)] == [name]


@pytest.mark.parametrize(
    ("text", "name"),
    [("Regards,\nMay Pinto", "May Pinto"), ("Thanks\n\nWill Fernando", "Will Fernando")],
)
def test_a_closing_name_may_start_with_an_everyday_given_name(text: str, name: str) -> None:
    assert [text[s.start : s.end] for s in names._closing_names(text)] == [name]


@pytest.mark.parametrize("text", ["Thanks,\nWill do it today.", "Regards,\nMay I ask again?"])
def test_an_everyday_word_alone_after_a_closing_is_no_name(text: str) -> None:
    assert list(names._closing_names(text)) == []


GIVEN_NAME_TERMS = Allowlist.from_terms([], ["Mark", "May", "Nopay"])


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Employee Name: KASUN MARK PERERA", "KASUN MARK PERERA"),
        ("Employee Name: RHEA MAY OCAMPO", "RHEA MAY OCAMPO"),
        ("Employee Name: Kasun Nopay", "Kasun"),
    ],
)
def test_a_single_word_guide_term_cuts_a_label_name_only_at_its_end(text: str, name: str) -> None:
    found = names.salutations(text, GIVEN_NAME_TERMS)
    assert [text[s.start : s.end] for s in found] == [name]


# --- names after a courtesy title (live check of 2026-11-13; synthetic names) ---


def _titled(text: str) -> list[str]:
    from kb_core.masking.names import salutations

    return [text[s.start : s.end] for s in salutations(text)]


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Mr. R W C P RATNAWEERA", ["R W C P RATNAWEERA"]),
        ("Miss. W.A.C.  DILRUKSHI", ["W.A.C.  DILRUKSHI"]),
        ("Ms. S N  LOKUGE", ["S N  LOKUGE"]),
        ("MS. T L W ABEYSEKARA", ["T L W ABEYSEKARA"]),
        ("Mrs Chamari Wijesinghe called today", ["Chamari Wijesinghe"]),
        ("Dr. Amal de Zoysa", ["Amal"]),  # a lower-case particle ends it; layer 4 reads the rest
        ("ask Mr Jayalath, please", ["Jayalath"]),
        ("Mr. Jayalath. The report is wrong", ["Jayalath"]),
        ("Mr. Jayalath Please check", ["Jayalath"]),
        ("110955\n Mr. M N M B JAYALATH \n\n 110855", ["M N M B JAYALATH"]),
    ],
)
def test_names_after_a_courtesy_title(text: str, names: list[str]) -> None:
    assert _titled(text) == names


@pytest.mark.parametrize(
    "text",
    [
        "Open MS Excel and export",  # a product, no full stop after MS
        "Mr. R",  # initials alone
        "Mr. and Mrs. are both options in the Title list",
        "The Dr field is 2500",
        "Ms.\nPlease check",  # the name must be on the title's line
        "PROF tax",
    ],
)
def test_no_name_after_a_title_look_alike(text: str) -> None:
    assert _titled(text) == []
