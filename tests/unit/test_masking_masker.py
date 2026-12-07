"""PiiMasker and MaskSession: five layers in one call, one numbering per ticket, local unmask and
the leak check. Synthetic values only."""

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import pytest

from kb_core.config import Settings
from kb_core.masking import Leak, MaskedText, Masker, MaskSession, PiiMasker, get_masker
from kb_core.masking.allowlist import Allowlist, file_terms
from kb_core.masking.engine import Span
from kb_core.masking.known import KnownValues
from kb_core.masking.masker import clear_masker_cache

pytestmark = pytest.mark.usefixtures("name_analyzer")


@pytest.fixture(autouse=True)
def _fresh_masker_cache() -> Any:
    clear_masker_cache()
    yield
    clear_masker_cache()


def _settings(patterns_file: Path | None = None) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, database_url="postgresql://x", masking_client_patterns_file=patterns_file
    )


def test_session_numbering_across_parts_and_unmask(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    a = s.mask("From Nimal Perera: my email is np@example.com").text
    b = s.mask("Hi Nimal, np@example.com").text
    assert a == "From <PERSON_1>: my email is <EMAIL_1>" and b == "Hi <PERSON_1>, <EMAIL_1>"
    assert (
        s.unmask("Dear <PERSON_1>, we replied to <EMAIL_1>. <PHONE_9>")
        == "Dear Nimal Perera, we replied to np@example.com. <PHONE_9>"
    )


def test_leaks_found_in_llm_output(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    s.mask("Nimal Perera cannot log in")
    leaks = s.find_leaks("Hi <PERSON_1>, call +94 77 123 4567 or ask Nimal Perera")
    assert sorted(leak.kind for leak in leaks) == ["PERSON", "PHONE"]
    assert "Nimal" not in repr(leaks) and "123" not in repr(leaks)


def test_mask_never_logs_values(masker: PiiMasker, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    s.mask("salary is 125000, email np@example.com, Nimal Perera")
    s.find_leaks("np@example.com and Nimal Perera and 125000 again")
    assert caplog.records, "the masker should log counts at DEBUG"
    for secret in ("125000", "np@example.com", "Nimal", "Perera"):
        assert secret not in caplog.text


def test_empty_and_long_input(masker: PiiMasker) -> None:
    assert masker.mask("   ").text == "   "
    assert masker.mask("").text == ""
    big = ("Hi Kasun, my NIC is 123456789V and phone 0771234567. " * 400)[:20000]
    t0 = time.process_time()  # CPU time: a busy machine must not fail the test
    out = masker.mask(big).text
    assert time.process_time() - t0 < 5 and "123456789V" not in out


def test_mask_returns_issued_masked_text(masker: PiiMasker) -> None:
    out = masker.mask("a@b.com")
    assert isinstance(out, MaskedText) and out.text == "<EMAIL_1>"
    assert isinstance(masker, Masker)


def test_masker_mask_starts_numbering_afresh_every_call(masker: PiiMasker) -> None:
    assert masker.mask("a@b.com and c@d.com").text == "<EMAIL_1> and <EMAIL_2>"
    assert masker.mask("c@d.com").text == "<EMAIL_1>"


def test_all_five_layers_compose() -> None:
    masker = PiiMasker(Allowlist.from_terms([]), {42: (re.compile(r"\d{4}-HQ"),)})
    s = masker.session(KnownValues(companies=("Lakeview Apparel",)), company_id=42)
    out = s.mask(
        "Hi Kasun, Lakeview Apparel staff (nimal@example.com, badge 0042-HQ) asked about "
        "ticket 12345678901234."
    ).text
    assert out == (
        "Hi <PERSON_1>, <COMPANY_1> staff (<EMAIL_1>, badge <EMPLOYEE_ID_1>) asked about "
        "ticket <NUMBER_1>."
    )


def test_client_patterns_apply_only_to_their_company() -> None:
    masker = PiiMasker(Allowlist.from_terms([]), {42: (re.compile(r"\d{4}-HQ"),)})
    assert masker.session(company_id=42).mask("badge 0042-HQ").text == "badge <EMPLOYEE_ID_1>"
    assert masker.session(company_id=7).mask("badge 0042-HQ").text == "badge 0042-HQ"
    assert masker.session().mask("badge 0042-HQ").text == "badge 0042-HQ"


def test_allow_list_keeps_terms_for_layers_two_to_five() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Grace Period", "Leave Balance", "Form 12345678"]))
    assert masker.mask("Hi Grace, the Grace Period is over").text == (
        "Hi <PERSON_1>, the Grace Period is over"
    )
    assert masker.mask("Open Leave Balance").text == "Open Leave Balance"
    assert masker.mask("Use Form 12345678 today").text == "Use Form 12345678 today"
    assert masker.mask("Use 12345678 today").text == "Use <NUMBER_1> today"


def test_a_multi_word_known_value_is_never_allow_listed() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Grace Period"]))
    s = masker.session(KnownValues(people=("Grace Period",)))
    assert s.mask("Ask Grace Period about it").text == "Ask <PERSON_1> about it"


def test_a_single_word_known_value_on_the_allow_list_is_skipped() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Payroll", "HR"]))
    s = masker.session(KnownValues(people=("Payroll",), companies=("HR",)))
    assert s.mask("Payroll sent the HR report").text == "Payroll sent the HR report"
    assert s.mapping == {}
    assert s.find_leaks("Payroll and HR") == []


def test_a_single_word_known_value_is_skipped_only_inside_the_allow_listed_term() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Grace Period"]))
    s = masker.session(KnownValues(people=("Grace",)))
    assert s.mask("Hi Grace, the Grace Period is over").text == (
        "Hi <PERSON_1>, the Grace Period is over"
    )


def test_a_single_word_known_value_off_the_allow_list_is_masked() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Payroll"]))
    s = masker.session(KnownValues(people=("Kasun",)))
    assert s.mask("Kasun asked Payroll").text == "<PERSON_1> asked Payroll"


def test_placeholders_in_the_input_are_never_reused() -> None:
    masker = PiiMasker(Allowlist.from_terms([]))
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    assert s.mask("<PERSON_1> asked, Nimal Perera replied").text == (
        "<PERSON_1> asked, <PERSON_2> replied"
    )
    assert s.unmask("<PERSON_1> / <PERSON_2>") == "<PERSON_1> / Nimal Perera"


def test_unmask_replaces_known_placeholders_in_one_pass(masker: PiiMasker) -> None:
    s = masker.session()
    s.mask("a@b.com")
    assert s.unmask("(<EMAIL_1>) <EMAIL_1> <EMAIL_2> <email_1> <EMAIL_1x>") == (
        "(a@b.com) a@b.com <EMAIL_2> <email_1> <EMAIL_1x>"
    )
    assert s.unmask("nothing to do") == "nothing to do"


def test_mapping_is_read_only_and_holds_first_surface_forms(masker: PiiMasker) -> None:
    s = masker.session()
    s.mask("Mail A@B.com or a@b.com, then c@d.com")
    assert dict(s.mapping) == {"<EMAIL_1>": "A@B.com", "<EMAIL_2>": "c@d.com"}
    with pytest.raises(TypeError):
        s.mapping["<EMAIL_3>"] = "x"  # type: ignore[index]


def test_find_leaks_does_not_report_placeholders_or_clean_text(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    s.mask("Nimal Perera, np@example.com")
    assert s.find_leaks("Hi <PERSON_1>, we wrote to <EMAIL_1> and <PHONE_9>.") == []
    assert s.find_leaks("") == []


def test_find_leaks_finds_originals_case_insensitively_and_once(masker: PiiMasker) -> None:
    s = masker.session()
    s.mask("Mail np@example.com")
    leaks = s.find_leaks("NP@example.COM, np@example.com and again Np@Example.com")
    assert [(leak.kind, leak.value.casefold()) for leak in leaks] == [("EMAIL", "np@example.com")]


def test_find_leaks_sees_an_original_next_to_a_placeholder() -> None:
    masker = PiiMasker(Allowlist.from_terms([]))
    s = masker.session(KnownValues(people=("Perera",)))
    s.mask("Mr Perera cannot log in")
    leaks = s.find_leaks("Dear <PERSON_1> Perera, please try again")
    assert [leak.kind for leak in leaks] == ["PERSON"]


def test_find_leaks_sees_every_form_that_was_masked(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    s.mask("Nimal Perera wrote. Hi Nimal, thanks.")
    assert s.mapping == {"<PERSON_1>": "Nimal Perera"}
    leaks = s.find_leaks("Please tell <PERSON_1> that Nimal can retry")
    assert [leak.kind for leak in leaks] == ["PERSON"]


def test_find_leaks_runs_layer_one_on_values_never_seen_in_the_ticket(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Sanduni Weerasinghe",), emails=("agent@example.com",)))
    leaks = s.find_leaks("Contact Sanduni Weerasinghe or agent@example.com")
    assert sorted(leak.kind for leak in leaks) == ["EMAIL", "PERSON"]


def test_find_leaks_respects_the_allow_list_for_patterns(masker: PiiMasker) -> None:
    s = PiiMasker(Allowlist.from_terms(["Form 12345678"])).session()
    assert s.find_leaks("Open Form 12345678") == []
    assert [leak.kind for leak in s.find_leaks("Open 12345678")] == ["NUMBER"]


def test_leak_repr_hides_the_value() -> None:
    leak = Leak("PERSON", "Nimal Perera", 1)
    assert repr(leak) == "Leak(kind='PERSON')" and "Nimal" not in str(leak)
    assert leak.value == "Nimal Perera" and leak.layer == 1
    assert leak == Leak("PERSON", "Nimal Perera", 1)


def _layers(leaks: list[Leak]) -> set[tuple[str, int]]:
    return {(leak.kind, leak.layer) for leak in leaks}


def test_a_leak_names_the_layer_that_detected_it() -> None:
    masker = PiiMasker(Allowlist.from_terms([]), {42: (re.compile(r"\d{4}-HQ"),)})
    s = masker.session(KnownValues(people=("Nimal Perera",)), company_id=42)
    s.mask("Nimal Perera, a@b.com, badge 0042-HQ, ref 12345678901")
    leaks = s.find_leaks("Nimal Perera, a@b.com, 0042-HQ, ref 12345678901")
    assert _layers(leaks) == {("PERSON", 1), ("EMAIL", 2), ("EMPLOYEE_ID", 3), ("NUMBER", 5)}


def test_a_presidio_only_original_repeated_in_the_output_reports_layer_four(
    masker: PiiMasker,
) -> None:
    s = masker.session()
    text = "I spoke to Chaminda Abeywardena and Lakmini Herath yesterday about the cut-off."
    assert "Chaminda" not in s.mask(text).text
    leaks = s.find_leaks("Please ask Chaminda Abeywardena to confirm.")
    assert _layers(leaks) == {("PERSON", 4)}


def test_a_value_masked_by_a_stronger_layer_reports_that_layer(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Chaminda Abeywardena",)))
    s.mask("Chaminda Abeywardena spoke to Lakmini Herath. Hi Lakmini, thanks")
    leaks = s.find_leaks("Chaminda Abeywardena, Lakmini and a@b.com")
    assert _layers(leaks) == {("PERSON", 1), ("PERSON", 4), ("EMAIL", 2)}


def test_find_leaks_reports_the_strongest_layer_when_a_value_is_found_two_ways(
    masker: PiiMasker,
) -> None:
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    s.mask("Hi Nimal, Nimal Perera wrote")  # "Nimal" by the salutation rule, then by layer 1
    assert _layers(s.find_leaks("Nimal Perera")) == {("PERSON", 1)}
    assert _layers(s.find_leaks("Nimal")) == {("PERSON", 1)}


def test_each_word_of_a_known_person_shares_the_placeholder_of_the_whole_name() -> None:
    masker = PiiMasker(Allowlist.from_terms([]))
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    out = s.mask("Nimal Perera wrote. Thanks Nimal, ask Perera").text
    assert out == "<PERSON_1> wrote. Thanks <PERSON_1>, ask <PERSON_1>"
    assert s.unmask(out) == "Nimal Perera wrote. Thanks Nimal Perera, ask Nimal Perera"


def test_a_word_of_a_known_person_on_the_allow_list_is_skipped_inside_the_term() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Grace Period"]))
    s = masker.session(KnownValues(people=("Grace Perera",)))
    assert s.mask("Hi Grace, the Grace Period is over, said Grace Perera").text == (
        "Hi <PERSON_1>, the Grace Period is over, said <PERSON_1>"
    )


def test_a_word_of_a_known_person_does_not_tear_up_an_email_address() -> None:
    masker = PiiMasker(Allowlist.from_terms([]))
    s = masker.session(KnownValues(people=("nimal perera",)))
    assert s.mask("write to nimal.perera@gmail.com or Nimal").text == (
        "write to <EMAIL_1> or <PERSON_1>"
    )


def test_session_has_no_value_in_its_repr(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Nimal Perera",)))
    s.mask("Nimal Perera")
    assert isinstance(s, MaskSession) and "Nimal" not in repr(s)


def test_get_masker_is_cached_and_loads_client_patterns(tmp_path: Path) -> None:
    file = tmp_path / "patterns.json"
    file.write_text(json.dumps({"42": [r"\d{4}-HQ"]}), encoding="utf-8")
    settings = _settings(file)
    first = get_masker(settings=settings)
    assert get_masker(settings=settings) is first
    assert first.session(company_id=42).mask("badge 0042-HQ").text == "badge <EMPLOYEE_ID_1>"
    assert first.mask("Hi HBS, hello").text == "Hi HBS, hello"  # allowlist.txt is loaded


def test_get_masker_with_a_connection_adds_the_guide_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kb_core.masking.masker.guide_terms", lambda conn: ["Zorbex Wizard"])
    plain = get_masker(settings=_settings())
    with_guides = get_masker(object(), settings=_settings())  # type: ignore[arg-type]
    assert with_guides is not plain
    assert get_masker(object(), settings=_settings()) is with_guides  # type: ignore[arg-type]
    assert with_guides.mask("Hi Zorbex Wizard,").text == "Hi Zorbex Wizard,"
    assert plain.mask("Hi Zorbex Wizard,").text == "Hi <PERSON_1>,"


def test_get_masker_fails_closed_when_the_patterns_file_is_missing(tmp_path: Path) -> None:
    missing = tmp_path / "nope.json"
    with pytest.raises(ValueError, match="MASKING_CLIENT_PATTERNS_FILE"):
        get_masker(settings=_settings(missing))
    with pytest.raises(ValueError, match="MASKING_CLIENT_PATTERNS_FILE"):
        get_masker(settings=_settings(tmp_path))  # a directory is not a file either
    assert get_masker(settings=_settings()).mask("a@b.com").text == "<EMAIL_1>"  # nothing cached


def test_get_masker_without_a_patterns_file_masks_without_client_patterns() -> None:
    masker = get_masker(settings=_settings())
    assert masker.session(company_id=42).mask("badge 0042-HQ").text == "badge 0042-HQ"


def test_a_word_of_a_known_name_takes_the_whole_names_placeholder_in_any_order() -> None:
    masker = PiiMasker(Allowlist.from_terms([]))
    s = masker.session(KnownValues(people=("Nimal Perera", "Chaminda Abeywardena")))
    out = s.mask("Hi Nimal, ask Chaminda. Nimal Perera wrote").text
    assert out == "Hi <PERSON_1>, ask <PERSON_2>. <PERSON_1> wrote"
    assert dict(s.mapping) == {"<PERSON_1>": "Nimal Perera", "<PERSON_2>": "Chaminda Abeywardena"}


def test_a_word_two_known_names_share_keeps_its_own_placeholder() -> None:
    masker = PiiMasker(Allowlist.from_terms([]))
    s = masker.session(KnownValues(people=("Nimal Perera", "Nimal Silva")))
    out = s.mask("Hi Nimal, Nimal Silva wrote").text
    assert out == "Hi <PERSON_1>, <PERSON_2> wrote"
    assert s.mapping["<PERSON_1>"] == "Nimal"  # never guessed to be the wrong Nimal


# a known name must not tear up a larger detection of another kind (review C1)


def test_a_known_company_in_an_email_domain_leaves_the_address_whole() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(companies=("Acmelanka",)))
    out = s.mask("Contact kasun.perera@acmelanka.example or Acmelanka").text
    # The model calls "Contact kasun.perera" a person: the address is masked whole, and "Contact"
    # (the part of its span outside the address) is masked with it.
    assert out.endswith("<EMAIL_1> or <COMPANY_1>") and "kasun" not in out
    assert s.mask("Write to kasun.perera@acmelanka.example or Acmelanka").text.endswith(
        "<EMAIL_1> or <COMPANY_1>"
    )


def test_a_company_alias_in_an_email_domain_leaves_the_address_whole() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(companies=("Zephyrix Pvt Ltd",)))
    assert (
        s.mask("Mail dilini@zephyrix.example, Zephyrix Pvt Ltd").text
        == "Mail <EMAIL_1>, <COMPANY_1>"
    )


def test_a_month_name_in_a_known_person_leaves_the_date_of_birth_whole() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("June Reyes",)))
    out = s.mask("My DOB: 5 June 1990, ask June Reyes").text
    assert "1990" not in out and "June" not in out and "5 " not in out
    assert "<DOB_1>" in out and "<PERSON_1>" in out


def test_a_name_inside_an_amount_leaves_the_amount_whole() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("Basic Perera",)))
    out = s.mask("Basic of 85,000 was paid to Basic Perera").text
    assert "85,000" not in out and "<AMOUNT_1>" in out and "<PERSON_1>" in out


# overlapping names from different layers become one (review C2)


@pytest.mark.parametrize(
    ("known", "text", "leaked"),
    [
        (("Nimal Perera",), "My colleague Nimal Silva from payroll agrees", "Silva"),
        (("Nimal Perera",), "Please ask Yasiru Perera to confirm", "Yasiru"),
        (("Nimal Perera",), "Nimal Perera Silva will call tomorrow", "Silva"),
        (("Nimal",), "Regards,\nNimal Perera", "Perera"),
    ],
)
def test_a_longer_name_around_a_known_name_is_masked_whole(
    masker: PiiMasker, known: tuple[str, ...], text: str, leaked: str
) -> None:
    out = masker.session(KnownValues(people=known)).mask(text).text
    assert leaked not in out and "<PERSON_" in out


def test_overlapping_names_of_two_layers_are_merged_into_their_union(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "Please ask Yasiru Perera to confirm"
    monkeypatch.setattr(
        "kb_core.masking.masker.find_names", lambda t, *_: [Span(11, 24, "PERSON", 4)]
    )
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("Nimal Perera",)))
    assert s.mask(text).text == "Please ask <PERSON_1> to confirm"
    assert s.mapping == {"<PERSON_1>": "Yasiru Perera"}
    assert _layers(s.find_leaks("Yasiru Perera")) == {("PERSON", 1)}


def test_names_that_only_touch_are_not_merged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "kb_core.masking.masker.find_names", lambda t, *_: [Span(6, 12, "PERSON", 4)]
    )
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("Nimal",)))
    assert s.mask("Nimal Perera").text == "<PERSON_1> <PERSON_2>"


# a word two known names share has its own placeholder, in either order (review I1)


@pytest.mark.parametrize(
    ("text", "masked", "bare"),
    [
        ("Hi Nimal, Nimal Silva wrote", "Hi <PERSON_1>, <PERSON_2> wrote", "<PERSON_1>"),
        (
            "Nimal Silva wrote. Hi Nimal, thanks",
            "<PERSON_1> wrote. Hi <PERSON_2>, thanks",
            "<PERSON_2>",
        ),
        (
            "Nimal Perera wrote. Hi Nimal, ask Nimal Silva",
            "<PERSON_1> wrote. Hi <PERSON_2>, ask <PERSON_3>",
            "<PERSON_2>",
        ),
    ],
)
def test_a_shared_word_never_unmasks_to_a_full_name(text: str, masked: str, bare: str) -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(
        KnownValues(people=("Nimal Perera", "Nimal Silva"))
    )
    assert s.mask(text).text == masked
    assert s.unmask(bare) == "Nimal"


# a name span that runs into an allow-listed term is cut back (review)


def test_a_name_span_that_is_only_function_words_and_a_term_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "kb_core.masking.masker.find_names", lambda t, *_: [Span(0, 16, "PERSON", 4)]
    )
    masker = PiiMasker(Allowlist.from_terms(["Leave Balance"]))
    assert masker.mask("My Leave Balance shows zero").text == "My Leave Balance shows zero"


def test_a_name_span_keeps_the_words_outside_the_allow_listed_term(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    masker = PiiMasker(Allowlist.from_terms(["Leave Balance"]))
    monkeypatch.setattr(
        "kb_core.masking.masker.find_names", lambda t, *_: [Span(0, 26, "PERSON", 4)]
    )
    assert masker.mask("Kasun Perera Leave Balance").text == "<PERSON_1> Leave Balance"
    monkeypatch.setattr(
        "kb_core.masking.masker.find_names", lambda t, *_: [Span(0, 30, "PERSON", 4)]
    )
    assert masker.mask("Our Leave Balance Kasun Perera").text == "Our Leave Balance <PERSON_1>"


def test_a_real_model_span_through_a_term_is_cut_back(masker: PiiMasker) -> None:
    text = "My Leave Balance shows zero after the Grace Period ended."
    assert masker.mask(text).text == text


# the leak check follows the allow-list like the masking does


def test_find_leaks_ignores_a_form_inside_an_allow_listed_term() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Grace Period"]))
    known = masker.session(KnownValues(people=("Grace Perera",)))
    known.mask("Hi Grace")
    assert known.find_leaks("the Grace Period is over") == []
    assert [leak.kind for leak in known.find_leaks("ask Grace")] == ["PERSON"]
    named = masker.session()
    named.mask("Hi Grace, bye")  # a name found by the salutation rule: layer 4
    assert named.find_leaks("the Grace Period is over") == []
    assert _layers(named.find_leaks("ask Grace")) == {("PERSON", 4)}


def test_find_leaks_still_reports_a_multi_word_known_form_inside_a_term() -> None:
    masker = PiiMasker(Allowlist.from_terms(["Grace Period"]))
    s = masker.session(KnownValues(people=("Grace Period",)))
    s.mask("Ask Grace Period")
    assert [leak.kind for leak in s.find_leaks("the Grace Period is over")] == ["PERSON"]


# a name span of the model must not swallow the detection next to it (re-review N1, N2, N3, N4)

DOB_AFTER_A_NAME = [
    ("Employee: Kamal Fernando\nDOB: 1990-05-12", ["1990", "05-12", "Kamal", "Fernando"]),
    ("Name: Kamal Fernando\nDOB: 05/06/1990\nSalary: 125000", ["05/06/1990", "125000", "Fernando"]),
    ("Employee: Kamal Fernando\nDate of Birth: 12 May 1990", ["1990", "12 May", "Kamal"]),
    ("Thanks Kamal Fernando\nDOB: 5 June 1990", ["1990", "5 June", "Fernando"]),
    ("Hi Kamal Fernando\nDOB: 1990-05-12", ["1990", "Kamal", "Fernando"]),
    ("Dear Kamal Fernando\nDOB: 1990-05-12", ["1990", "Kamal", "Fernando"]),
    ("Kamal Fernando - Rs 85,000", ["85,000", "Kamal", "Fernando"]),
    ("Kamal Fernando\nRs 85,000 was paid", ["85,000", "Fernando"]),
    ("Kamal Fernando 077-123 4567", ["123 4567", "Fernando"]),
    ("Kamal Fernando\nkamal.f@example.com", ["kamal.f", "Fernando"]),
]


@pytest.mark.parametrize(("text", "gone"), DOB_AFTER_A_NAME)
def test_a_known_name_next_to_a_detection_leaves_both_masked(text: str, gone: list[str]) -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("Kamal Fernando",)))
    out = s.mask(text).text
    assert [g for g in gone if g in out] == []


@pytest.mark.parametrize(("text", "gone"), DOB_AFTER_A_NAME)
def test_a_name_the_model_finds_next_to_a_detection_leaves_both_masked(
    text: str, gone: list[str]
) -> None:
    out = PiiMasker(Allowlist.from_terms([])).mask(text).text
    assert [g for g in gone if g in out] == []


def test_a_surname_next_to_a_dob_line_is_masked_with_the_dob() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("Nimal Perera",)))
    out = s.mask("Mr Perera\nDOB: 5 June 1990").text
    assert "Perera" not in out and "1990" not in out and "5 June" not in out


def test_a_known_company_next_to_an_amount_is_masked() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(companies=("Zephyrix Pvt Ltd",)))
    assert s.mask("Zephyrix Rs 85,000 - shows").text == "<COMPANY_1> <AMOUNT_1> - shows"
    out = s.mask("Zephyrix - Rs 85,000 / Kamal Silva -").text
    assert "Zephyrix" not in out and "85,000" not in out


def test_a_known_name_stays_masked_next_to_a_literal_placeholder_and_an_amount() -> None:
    # A pay word is no longer part of an amount (final review I6), and "Basic" of a known
    # "Basic Perera" is an everyday word (rulings R-a), so the name here is "Kasun Perera".
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("Kasun Perera",)))
    out = s.mask("Kasun <PERSON_1>Rs 85,000").text
    assert "Kasun" not in out and "85,000" not in out


@pytest.mark.parametrize(
    ("known", "text", "gone"),
    [
        (("Nimal Silva",), "<PERSON_7> Silva <PERSON_1>", ["Silva"]),
        (("Nimal Perera",), "Perera - <EMAIL_3> Thanks In Advance", ["Perera"]),
        (
            ("Nimal Silva", "Kamal Silva"),
            "<EMAIL_3> Nimal Silva - Kamal - <PERSON_7> Silva",
            ["Nimal", "Kamal"],
        ),
        (("Basic Perera",), "Basic Perera <PERSON_1>", ["Perera", "Basic"]),
    ],
)
def test_a_known_name_next_to_a_literal_placeholder_is_masked(
    known: tuple[str, ...], text: str, gone: list[str]
) -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=known))
    out = s.mask(text).text
    assert [g for g in gone if g in out] == []
    assert "<PERSON_7>" not in out or "<PERSON_7>" in text


def test_an_initial_in_front_of_an_allow_listed_term_is_not_taken_for_a_function_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "A. Perera Leave Balance"
    monkeypatch.setattr(
        "kb_core.masking.masker.find_names", lambda t, *_: [Span(0, 23, "PERSON", 4)]
    )
    masker = PiiMasker(Allowlist.from_terms(["Leave Balance"]))
    assert masker.mask(text).text == "<PERSON_1> Leave Balance"


# the part of a detection that loses to a stronger one on a partial overlap is still masked


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("Call +94 77 123 4567 LKR 125,000.00 today", ["123 4567", "125,000.00"]),
        ("Kamal Fernando +94 77 123 4567 LKR 125,000.00", ["Fernando", "125,000.00", "4567"]),
        ("Salary: 125000\nEmployee No: 4521", ["125000", "4521"]),
        ("born on 12 May 1990\nUSD 1,200.50", ["1990", "1,200.50"]),
        ("Emp 204560 USD 1,200.50", ["204560", "1,200.50"]),
    ],
)
def test_overlapping_detections_of_two_kinds_are_all_masked(text: str, gone: list[str]) -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(
        KnownValues(people=("Kamal Fernando",), phones=("+94771234567",))
    )
    out = s.mask(text).text
    assert [g for g in gone if g in out] == []


def test_a_detection_that_touches_a_literal_placeholder_is_cut_not_dropped() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session()
    out = s.mask("<PERSON_1>Rs 85,000 and 85,000 Rs<EMAIL_2>").text
    assert "85,000" not in out


# cost: many addresses on a known company's domain (re-review 2, I1)


def test_many_addresses_on_a_known_companys_domain_are_masked_quickly() -> None:
    text = "\n".join(f"user{n}@acmelanka.example" for n in range(700))
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(companies=("Acmelanka",)))
    start = time.process_time()
    out = s.mask(text).text
    assert time.process_time() - start < 3
    assert "acmelanka" not in out and out.count("<EMAIL_") == 700 and "<COMPANY_" not in out


def test_many_addresses_with_names_around_them_are_masked_quickly() -> None:
    lines = (
        f"Hi Kamal Fernando, user{n}@acmelanka.example Zephyrix 077-123 4567" for n in range(250)
    )
    s = PiiMasker(Allowlist.from_terms([])).session(
        KnownValues(people=("Kamal Fernando",), companies=("Acmelanka", "Zephyrix"))
    )
    start = time.process_time()
    out = s.mask("\n".join(lines)).text
    assert time.process_time() - start < 3
    assert "Kamal" not in out and "Zephyrix" not in out and "acmelanka" not in out


# a known name glued to a neighbour by a hyphen (re-review 2)


@pytest.mark.parametrize(
    "text",
    [
        "Kamal Fernando-HR",
        "HR-Kamal Fernando",
        "Hi-Kamal Fernando",
        "x-Kamal Fernando.pdf",
        "Payslip-Kamal Fernando-March",
        "Re:Leave-Kamal",
        "Regards-Kamal",
    ],
)
def test_a_known_name_glued_to_a_neighbour_by_a_hyphen_is_masked(text: str) -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(KnownValues(people=("Kamal Fernando",)))
    out = s.mask(text).text
    assert "Kamal" not in out and "Fernando" not in out


def test_a_known_company_glued_by_a_hyphen_is_masked() -> None:
    s = PiiMasker(Allowlist.from_terms([])).session(
        KnownValues(companies=("Teaberry Holdings Pvt Ltd",))
    )
    out = s.mask("Poya-Teaberry Holdings Pvt Ltd and Teaberry Holdings-Poya").text
    assert "Teaberry" not in out and "Holdings" not in out


# a signature with a title line (final review I1, M5)


def test_a_title_line_under_a_known_signature_stays_and_the_name_unmasks_whole(
    masker: PiiMasker,
) -> None:
    s = masker.session(KnownValues(people=("Dilani Jayawardena", "Kavindu Ranasinghe")))
    text = "Leave report is blank.\n\nRegards,\nDilani Jayawardena\nSenior HR Executive\nAcme"
    out = s.mask(text).text
    assert "Senior HR Executive" in out and "Dilani" not in out
    assert all("\n" not in value for value in s.mapping.values())
    assert s.unmask("Hi <PERSON_1>,") == "Hi Dilani Jayawardena,"


@pytest.mark.parametrize(
    ("stored", "text"),
    [
        ("Jhun Mark Villanueva", "Mark Villanueva wrote; Jhun Mark Villanueva agreed"),
        ("Ma. Lourdes Santos", "Lourdes Santos wrote; Ma. Lourdes Santos agreed"),
        (
            "TISSA KARUNARATNE",
            "pls ask tissa. Thanks Tissa. Karunaratne approved; karunaratne too.",
        ),
    ],
)
def test_one_known_person_gets_one_placeholder_for_any_part_of_the_name(
    masker: PiiMasker, stored: str, text: str
) -> None:
    s = masker.session(KnownValues(people=(stored, "Kavindu Ranasinghe")))
    out = s.mask(text).text
    words = [w.strip(".").casefold() for w in stored.split() if len(w.strip(".")) > 2]
    assert not any(w in out.casefold() for w in words), out
    assert dict(s.mapping) == {"<PERSON_1>": stored}


def test_a_known_one_word_name_keeps_its_own_placeholder_after_a_longer_name() -> None:
    masker = PiiMasker(Allowlist.from_terms([]))
    s = masker.session(KnownValues(people=("Nimal",)))
    s.mask("Regards,\nNimal Perera")
    assert s.mask("Hi Nimal").text == "Hi <PERSON_2>"
    assert s.unmask("<PERSON_2>") == "Nimal"


# names stick within a session (final review I3)


@pytest.mark.parametrize(
    "parts",
    [
        ["Leave of Pradeep Kumarasinghe is not approved. Pradeep - please confirm."],
        ["Leave of Pradeep Kumarasinghe is not approved.", "Pradeep - please confirm."],
        ["Leave of Pradeep Kumarasinghe is not approved.", "@Pradeep pls check"],
        ["Leave of Pradeep Kumarasinghe is not approved.", "PRADEEP confirmed it"],
        ["Pradeep - please confirm. Leave of Pradeep Kumarasinghe is not approved."],
    ],
)
def test_a_first_name_alone_after_the_full_name_is_masked(
    masker: PiiMasker, parts: list[str]
) -> None:
    s = masker.session()
    out = " ".join(s.mask(part).text for part in parts)
    assert "pradeep" not in out.casefold() and "kumarasinghe" not in out.casefold()
    assert set(re.findall(r"<PERSON_\d+>", out)) == {"<PERSON_1>"}


def test_a_learned_name_word_that_is_an_everyday_word_needs_a_greeting(
    masker: PiiMasker,
) -> None:
    s = masker.session()
    s.mask("Please ask Rhea May Ocampo to approve it.")
    assert s.mask("The salary for May is wrong. Hi May,").text == (
        "The salary for May is wrong. Hi <PERSON_1>,"
    )


# known values as Freshdesk stores them (final review I4, rulings R-a)


def test_a_lower_case_name_with_no_vector_is_masked(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Nimesha", "Kavindu Ranasinghe")))
    assert s.mask("nimesha asked about the roster").text == "<PERSON_1> asked about the roster"


def test_an_everyday_word_of_a_known_name_stays_a_word(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Rhea May Ocampo", "Kavindu Ranasinghe")))
    out = s.mask("Hi May, the salary for May is wrong. You may need to mark it.").text
    assert out == "Hi <PERSON_1>, the salary for May is wrong. You may need to mark it."


def test_other_contacts_are_masked_by_their_full_name_only(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Kavindu Ranasinghe",), contacts=("Rhea May Ocampo",)))
    out = s.mask("Rhea May Ocampo wrote about the salary for May.").text
    assert out == "<PERSON_1> wrote about the salary for May."


# only the hand-kept everyday words need a greeting (final re-review, Deviation 1)

_ALONE = [
    "{w} approved the leave yesterday.",
    "Please ask {w} to check the payslip.",
    "{w}'s leave is not shown.",
    "The request was sent by {w} on Monday.",
    "I spoke to {w} about it.",
    "Mr. {w} will confirm.",
    "cc {w}",
    "{w} - please confirm.",
]


@pytest.mark.parametrize(
    ("word", "full"),
    [
        ("Dias", "Nirosha Dias"),
        ("Costa", "Ruwan Costa"),
        ("Pinto", "Ajith Pinto"),
        ("Islam", "Rafiqul Islam"),
        ("Saman", "Saman Kumara"),
        ("Silva", "Kasun Silva"),
        ("Santos", "Joy Santos"),
        ("Rhea", "Rhea Santos Villanueva"),
    ],
)
@pytest.mark.parametrize("template", _ALONE)
def test_a_name_word_off_the_everyday_list_is_masked_alone(
    masker: PiiMasker, word: str, full: str, template: str
) -> None:
    out = masker.session(KnownValues(people=(full,))).mask(template.format(w=word)).text
    assert not re.search(rf"\b{word}\b", out), out


@pytest.mark.parametrize(
    ("full", "text", "kept"),
    [
        ("Rhea May Ocampo", "The salary for May is wrong.", "May"),
        ("Rhea May Ocampo", "We may check it.", "may"),
        # (Presidio itself takes "Mark" at the start of a sentence for a name, as it always did)
        ("Jhun Mark Villanueva", "The Mark Attendance screen is blank.", "Mark"),
        ("Jhun Mark Villanueva", "I mark it as done.", "mark"),
        ("Will Torres", "Will you check it?", "Will"),
        ("Will Torres", "We will check it.", "will"),
    ],
)
def test_an_everyday_word_of_a_name_stays_readable_as_a_word(
    masker: PiiMasker, full: str, text: str, kept: str
) -> None:
    out = masker.session(KnownValues(people=(full,))).mask(text).text
    assert re.search(rf"\b{kept}\b", out), out


@pytest.mark.parametrize(
    ("full", "text"),
    [
        ("Rhea May Ocampo", "Hi May, the leave is wrong."),
        ("Jhun Mark Villanueva", "Thanks Mark."),
        ("Will Torres", "Dear Will, please check."),
    ],
)
def test_an_everyday_word_of_a_name_is_masked_after_a_greeting(
    masker: PiiMasker, full: str, text: str
) -> None:
    out = masker.session(KnownValues(people=(full,))).mask(text).text
    assert full.split()[0] not in out and full.split()[1] not in out, out


# a single-word guide term never exempts or cuts a name (rulings R-c, final review I5)


@pytest.fixture
def guide_masker(name_analyzer: object) -> PiiMasker:
    return PiiMasker(Allowlist.from_terms(file_terms(), ["Mark", "May", "Grace", "Pass Mark"]))


@pytest.mark.parametrize(
    ("known", "text", "gone"),
    [
        ((), "Jhun Mark Villanueva cannot log in.", ["Jhun", "Mark", "Villanueva"]),
        (
            (),
            "Please ask Mary Grace Santos and Rhea May Ocampo.",
            ["Mary", "Grace", "Santos", "Rhea", "May", "Ocampo"],
        ),
        (("Jhun Mark Villanueva", "Ana Cruz"), "Hi Mark, the report fails.", ["Mark"]),
        (("Ana Cruz", "Mary Grace Santos"), "Thanks Grace.", ["Grace"]),
    ],
)
def test_a_single_word_guide_term_never_exempts_or_cuts_a_name(
    guide_masker: PiiMasker, known: tuple[str, ...], text: str, gone: list[str]
) -> None:
    out = guide_masker.session(KnownValues(people=known)).mask(text).text
    assert [g for g in gone if re.search(rf"\b{g}\b", out)] == [], out


def test_one_name_cut_by_nothing_is_one_placeholder(guide_masker: PiiMasker) -> None:
    out = guide_masker.mask("Jhun Mark Villanueva cannot log in.").text
    assert out == "<PERSON_1> cannot log in."


def test_a_multi_word_guide_term_still_exempts_a_known_word(guide_masker: PiiMasker) -> None:
    s = guide_masker.session(KnownValues(people=("Jhun Mark Villanueva", "Ana Cruz")))
    assert s.mask("The Pass Mark is 40, Mark.").text == "The Pass Mark is 40, <PERSON_1>."


# a one-word guide term the name layer takes stays the guides' word (final re-review NB-1, NB-5,
# NB-7): product words with no vector, a name grown over them, names learned from false hits


@pytest.fixture
def product_masker(name_analyzer: object) -> PiiMasker:
    guide = ["Nopay", "Shortleave", "Paysheet", "Mark", "Grace", "Payroll", "Pass Mark"]
    return PiiMasker(Allowlist.from_terms(file_terms(), guide))


PRODUCT_SENTENCES = [
    "The {w} deduction is wrong for March.",
    "Please check {w} for my team.",
    "{w} is not working since Monday.",
    "Go to Payroll > {w} and click Save.",
    "Why is the {w} report empty?",
    "{w} deduction wrong",  # a search query
]


@pytest.mark.parametrize("word", ["Nopay", "Shortleave", "Paysheet"])
@pytest.mark.parametrize("sentence", PRODUCT_SENTENCES)
def test_a_one_word_guide_term_is_not_taken_for_a_name(
    product_masker: PiiMasker, word: str, sentence: str
) -> None:
    text = sentence.format(w=word)
    assert product_masker.mask(text).text == text


def test_the_leak_check_lets_a_guide_term_through(product_masker: PiiMasker) -> None:
    s = product_masker.session(KnownValues(people=("Kasun Wickramage", "Ana Cruz")))
    s.mask("The Nopay deduction of Kasun Wickramage is wrong.")
    assert s.find_leaks("Please open **Nopay** and check the nopay days.") == []


def test_a_name_is_not_grown_over_a_guide_term(product_masker: PiiMasker) -> None:
    out = product_masker.mask("Kasun Wickramage Nopay is wrong. Later the Nopay report failed.")
    assert "Kasun" not in out.text and "Wickramage" not in out.text
    assert out.text.count("Nopay") == 2


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("Grace Wickramasinghe cannot apply leave.", "<PERSON_1> cannot apply leave."),
        ("From: Mark Silva\nSent: Monday", "From: <PERSON_1>\nSent: Monday"),
    ],
)
def test_a_full_name_keeps_its_everyday_given_name(
    product_masker: PiiMasker, text: str, masked: str
) -> None:
    assert product_masker.mask(text).text == masked


@pytest.mark.parametrize(
    ("known", "text", "masked"),
    [
        (
            ("Jhun Mark Villanueva", "Ana Cruz"),
            "Hi Mark, the Pass Mark is wrong.",
            "Hi <PERSON_1>, the Pass Mark is wrong.",
        ),
        (("Ana Cruz", "Mary Grace Santos"), "Thanks Grace.", "Thanks <PERSON_1>."),
    ],
)
def test_a_guide_term_that_is_a_word_of_a_known_name_is_still_masked(
    product_masker: PiiMasker, known: tuple[str, ...], text: str, masked: str
) -> None:
    assert product_masker.session(KnownValues(people=known)).mask(text).text == masked


@pytest.mark.parametrize(
    ("first", "later", "phrase"),
    [
        ("Hi Kasun Shortleave, it is not approved.", "Shortleave is needed today.", "Shortleave"),
        ("Dear Nimal Nopay\nThe Nopay days are wrong.", "Nopay must be 2.", "Nopay"),
        ("Hi OT Hours,", "The OT Hours report is blank.", "OT Hours"),
        ("Dear Monday Payroll Run", "The Monday Payroll Run failed.", "Monday Payroll Run"),
    ],
)  # fmt: skip
def test_a_phrase_that_is_no_name_is_not_learned(
    product_masker: PiiMasker, first: str, later: str, phrase: str
) -> None:
    s = product_masker.session()
    s.mask(first)
    assert phrase in s.mask(later).text


def test_the_name_words_of_a_span_with_other_words_are_still_learned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the model took "Leave of Pradeep Kumarasiri" whole; "of" is no name word, but the run
    # "Pradeep Kumarasiri" is still remembered, so the later "Pradeep" is masked
    text = "Leave of Pradeep Kumarasiri is pending. Pradeep - please check."
    monkeypatch.setattr(
        "kb_core.masking.masker.find_names", lambda t, *_: [Span(0, 27, "PERSON", 4)]
    )
    out = PiiMasker(Allowlist.from_terms([])).mask(text).text
    assert "Pradeep" not in out and "Kumarasiri" not in out, out


def test_a_hand_kept_single_word_term_still_exempts_a_name(masker: PiiMasker) -> None:
    assert masker.mask("Hasitha says the Timesheet fails").text == (
        "<PERSON_1> says the Timesheet fails"
    )


# product words, labels and label names (final review M2, M3)


@pytest.mark.parametrize(
    "text",
    [
        "System.NullReferenceException at LeaveApply; SqlException",
        "PhilHealth and Pag-IBIG, BPJS Ketenagakerjaan and BPJS Kesehatan",
        "Tunjangan Hari Raya before Lebaran; Vesak holiday; Alphalist; EPF, ETF and SSS",
    ],
)
def test_product_and_statutory_words_are_kept(masker: PiiMasker, text: str) -> None:
    assert masker.mask(text).text == text


def test_labels_stay_and_their_values_are_masked(masker: PiiMasker) -> None:
    assert masker.mask("NIC: 901234567V Tel: 0771234567").text == (
        "NIC: <NATIONAL_ID_1> Tel: <PHONE_1>"
    )


def test_an_all_caps_name_after_a_label_is_masked(masker: PiiMasker) -> None:
    out = masker.mask("EMPLOYEE: TISSA KARUNARATNE\nDOB: 12/05/1990").text
    assert out == "EMPLOYEE: <PERSON_1>\n<DOB_1>"


# the leak check for the reply assistant (final review I8, rulings R-b)


def _leaks(leaks: list[Leak]) -> set[tuple[str, str, int, bool]]:
    return {(leak.kind, leak.value, leak.layer, leak.echo) for leak in leaks}


def test_a_leak_says_whether_it_echoes_a_value_of_the_ticket(masker: PiiMasker) -> None:
    s = masker.session(KnownValues(people=("Nimal Perera", "Kavindu Ranasinghe")))
    s.mask("Nimal Perera's basic salary is 85,000.00 and his Emp No is 1045.")
    draft = (
        "Hi <PERSON_1>, if the **Basic Salary** is **LKR 100,000** the deduction is "
        "**LKR 6,666.67** (e.g. **Emp No 1001**). Your basic of Rs 85,000 stays; ask Kavindu."
    )
    leaks = _leaks(s.find_leaks(draft))
    assert ("AMOUNT", "Rs 85,000", 2, True) in leaks  # the ticket's own amount, written anew
    assert {(k, e) for k, _, _, e in leaks} == {
        ("AMOUNT", True),
        ("AMOUNT", False),
        ("EMPLOYEE_ID", False),
        ("PERSON", False),  # an agent's name: layer 1, never in the ticket
    }
    assert ("PERSON", "Kavindu", 1, False) in leaks


def test_a_word_of_a_name_the_session_replaced_is_an_echo(masker: PiiMasker) -> None:
    s = masker.session()
    s.mask("Leave of Pradeep Kumarasinghe is not approved.")
    assert {(leak.kind, leak.echo) for leak in s.find_leaks("Hi Pradeep, sorry")} == {
        ("PERSON", True)
    }


def test_the_leak_check_uses_the_masking_case_rule_for_one_word_names(
    masker: PiiMasker,
) -> None:
    s = masker.session(KnownValues(people=("Rhea May Ocampo", "Kavindu Ranasinghe")))
    s.mask("Hi May, Mark the leave as approved.")
    assert s.find_leaks("You may need to mark the attendance.") == []
    assert {(leak.kind, leak.echo) for leak in s.find_leaks("Hi May, thanks")} == {("PERSON", True)}
    # A replaced word is flagged wherever it is capitalised: the check errs on blocking.
    assert [leak.kind for leak in s.find_leaks("The salary for May is wrong.")] == ["PERSON"]


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("Total Rs**85,000** today", "85,000"),
        ("Total USD`1,200` today", "1,200"),
        ("gross of **100,000**", "100,000"),
    ],
)
def test_markdown_marks_never_hide_a_value(masker: PiiMasker, text: str, gone: str) -> None:
    s = masker.session()
    assert gone not in s.mask(text).text
    assert [leak.kind for leak in s.find_leaks(text)] == ["AMOUNT"]


def test_stray_placeholders_are_reported(masker: PiiMasker) -> None:
    s = masker.session()
    s.mask("Nimal Perera wrote from np@example.com")
    text = (
        "<PERSON_1> <EMAIL_1> <Person_1> <person_1> <PERSON 1> [PERSON_1] PERSON_1 "
        "\\<PERSON_1\\> &lt;PERSON_1&gt; <PERSON_9> <EMAIL_4> <PERSON_9> person 1 day"
    )
    assert s.stray_placeholders(text) == [
        "<Person_1>",
        "<person_1>",
        "<PERSON 1>",
        "[PERSON_1]",
        "PERSON_1",
        "\\<PERSON_1\\>",
        "&lt;PERSON_1&gt;",
        "<PERSON_9>",
        "<EMAIL_4>",
    ]
    assert s.stray_placeholders("Hi <PERSON_1>, we wrote to <EMAIL_1>.") == []


# fresh final review of the second fix round (I-4): a one-word guide term that is a given name
# is a name after a greeting, a title or a closing; contacts and learned names count too


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("Hi Mark,\nPlease check the payslip.", "Hi <PERSON_1>,\nPlease check the payslip."),
        ("Hi Grace,\nmy leave is not showing.\nThanks,\nGrace",
         "Hi <PERSON_1>,\nmy leave is not showing.\nThanks,\n<PERSON_1>"),
        ("Regards,\nGrace\nHR Executive", "Regards,\n<PERSON_1>\nHR Executive"),
        ("Dear Grace,\nthe report is blank.", "Dear <PERSON_1>,\nthe report is blank."),
    ],
)  # fmt: skip
def test_a_guide_term_after_a_greeting_title_or_closing_is_a_name(
    product_masker: PiiMasker, text: str, masked: str
) -> None:
    assert product_masker.mask(text).text == masked


@pytest.mark.parametrize(
    "text", ["Mark the attendance for Monday.", "The Grace days are wrong.", "Hi team, Mark it."]
)
def test_a_guide_term_with_no_greeting_or_title_stays(product_masker: PiiMasker, text: str) -> None:
    assert product_masker.mask(text).text == text


def test_a_contact_greeted_by_a_guide_term_is_masked(product_masker: PiiMasker) -> None:
    s = product_masker.session(KnownValues(contacts=("Grace Perera",)))
    out = s.mask("Hi Grace,\nThe leave of Grace Perera is wrong.").text
    assert "Grace" not in out and "Perera" not in out


def test_a_full_name_that_starts_with_a_guide_term_is_learned(product_masker: PiiMasker) -> None:
    s = product_masker.session()
    s.mask("Grace Wickramasinghe cannot apply leave.")
    assert "wickramasinghe" not in s.mask("pls check wickramasinghe leave").text


def test_headerless_staff_list_is_masked(masker: PiiMasker) -> None:
    """The shape that leaked in the live check of 2026-11-13, with synthetic people."""
    text = (
        "Please immediately do the same for the following 03 as well\n\n\n"
        " 110955 \n Ms. S N  LOKUGE \n\n\n"
        " 111052 \n Miss. W.A.C.  DILRUKSHI \n\n\n"
        " 111045 \n Mr. R W C P RATNAWEERA \n"
    )
    session = masker.session()
    out = session.mask(text).text

    for value in ("LOKUGE", "DILRUKSHI", "RATNAWEERA", "110955", "111052", "111045", "W.A.C"):
        assert value not in out
    assert "Please immediately do the same for the following 03 as well" in out
    assert out.count("<PERSON_") == 3 and out.count("<NUMBER_") == 3
    assert session.unmask(out).split() == text.split()  # a name's inner spaces are tidied
    leaked = session.find_leaks("Updated for Ms. LOKUGE (110955).")
    assert {leak.kind for leak in leaked} == {"PERSON", "NUMBER"} and all(
        leak.echo for leak in leaked
    )


# a leave type taken for a name (live check of 2026-11-25): "Lieu Leave" became a PERSON, its
# word "Leave" was then masked everywhere, and the leak check blocked the reply that named it


@pytest.fixture
def file_masker(name_analyzer: object) -> PiiMasker:
    """The masker with the hand-kept allow-list only, as it runs without the guides."""
    return PiiMasker(Allowlist.from_terms(file_terms()))


LIEU_LEAVE_TICKET = (
    "Hi, We have identified an issue with an employee's Lieu Leave balance. We are unable to "
    'update the balance through the "Update Leave Balance" page, as the system indicates that '
    'there is a pending leave application. However, upon checking the "Leave History and '
    'Cancellation" page, we confirmed that all leave applications have either been approved or '
    "rejected. We need to update the employee's Lieu Leave balance accordingly. "
    "Employee No : 004821 ( Ravindu Kalansooriya )"
)


def test_a_leave_type_is_not_taken_for_a_name(file_masker: PiiMasker) -> None:
    s = file_masker.session(KnownValues(people=("Tharindi Abeykoon",)))
    out = s.mask(f"Description:{LIEU_LEAVE_TICKET}").text

    for term in ("Lieu Leave balance", "Update Leave Balance", "Leave History and Cancellation"):
        assert term in out, out
    assert "Ravindu" not in out and "Kalansooriya" not in out and "004821" not in out
    assert out.count("<PERSON_") == 1


LEAVE_TYPE_SENTENCES = [
    "The employee's {t} balance is wrong.",
    "{t} balance not updating",  # a subject line
    "Please check {t} for March.",
    "Unable to apply {t} since Monday.",
]


# the standard leave types the name layer took for a person before they were allow-listed
@pytest.mark.parametrize(
    "leave_type",
    [
        "Casual Leave",
        "Sick Leave",
        "Short Leave",
        "Maternity Leave",
        "Nopay Leave",
        "Bereavement Leave",
        "Hajj Leave",
        "Overseas Leave",
        "Lieu Leave",
    ],
)
@pytest.mark.parametrize("sentence", LEAVE_TYPE_SENTENCES)
def test_a_standard_leave_type_is_not_masked(
    file_masker: PiiMasker, leave_type: str, sentence: str
) -> None:
    text = sentence.format(t=leave_type)
    assert file_masker.mask(text).text == text


def test_a_name_next_to_a_leave_type_is_still_masked(file_masker: PiiMasker) -> None:
    out = file_masker.mask("The Sick Leave of Nadeesha Gunawardhana and Casual Leave are wrong.")
    assert out.text == "The Sick Leave of <PERSON_1> and Casual Leave are wrong."


def test_the_leak_check_lets_a_leave_type_through(file_masker: PiiMasker) -> None:
    s = file_masker.session(KnownValues(people=("Tharindi Abeykoon",)))
    s.mask(f"Description:{LIEU_LEAVE_TICKET}")
    reply = (
        "Please open **Leave History and Cancellation** and cancel the pending Lieu Leave "
        "application, then update the Lieu Leave balance on the Update Leave Balance page."
    )
    assert s.find_leaks(reply) == []
    assert [leak.kind for leak in s.find_leaks("The balance of Ravindu is fixed.")] == ["PERSON"]


# screen names that broke drafts in the live check of 2026-11-25: a module name taken for a
# person ("Item Upload"), and a menu name holding a word of an agent account's name ("Data")


def test_a_pay_item_upload_subject_keeps_its_screen_name(file_masker: PiiMasker) -> None:
    s = file_masker.session(KnownValues(people=("Tharindi Abeykoon",)))
    out = s.mask("Subject:Pay Item Upload Error - Incorrect Employee Number Validation.").text
    assert "Pay Item Upload" in out, out
    reply = "The Pay Item Upload fails when the Item Upload file has a wrong employee number."
    assert s.find_leaks(reply) == []


def test_a_menu_name_with_a_word_of_an_agent_account_passes(file_masker: PiiMasker) -> None:
    s = file_masker.session(KnownValues(people=("Tharindi Abeykoon", "Data Sync Agent")))
    s.mask("Description:Please create a view-only user for our audit team.")
    reply = "1. Go to **Data Security > Security Groups**.\n2. Click **Add New**."
    assert s.find_leaks(reply) == []
    assert [leak.kind for leak in s.find_leaks("Data will call you.")] == ["PERSON"]
