"""Layer 4: names. Presidio + spaCy `en_core_web_lg`, plus a salutation rule. Synthetic names only.

The salutation rule needs no model, so its cases run through `names.salutations` and do not depend
on what spaCy happens to predict. Only the cases that go through `names.find` do.
"""

import logging

import pytest

from kb_core.masking import names
from kb_core.masking.engine import Span
from kb_core.masking.types import MaskingUnavailableError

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
        "Regards,\n\nRuwan",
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


# the analyzer


def test_the_analyzer_is_built_once() -> None:
    assert names.analyzer() is names.analyzer()


def test_a_missing_model_is_an_error_not_a_download(monkeypatch: pytest.MonkeyPatch) -> None:
    import spacy.util

    monkeypatch.setattr(spacy.util, "is_package", lambda name: False)
    with pytest.raises(MaskingUnavailableError, match="en_core_web_lg"):
        names.analyzer.__wrapped__()


def test_presidio_logging_is_turned_down() -> None:
    assert logging.getLogger("presidio-analyzer").level == logging.ERROR


def test_finding_names_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        names.find("Dear Dilani Fernando, Maria Santos approved it.")
    assert "Dilani" not in caplog.text
    assert "Santos" not in caplog.text
    assert [r for r in caplog.records if r.name.startswith("presidio")] == []
