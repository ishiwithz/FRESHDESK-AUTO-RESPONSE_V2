import copy
import dataclasses
import pickle
from dataclasses import FrozenInstanceError

import pytest

from kb_core.config import Settings
from kb_core.masking import (
    MaskedText,
    Masker,
    default_masker,
    issue_masked_text,
)
from kb_core.masking.masker import clear_masker_cache
from tests.support.fake_masker import FakeMasker


def test_direct_construction_is_refused() -> None:
    with pytest.raises(TypeError, match=r"issued by kb_core.masking"):
        MaskedText("raw ticket text")


def test_issue_creates_masked_text() -> None:
    m = issue_masked_text("hello <EMAIL_1>")
    assert m.text == "hello <EMAIL_1>" and m == issue_masked_text("hello <EMAIL_1>")


def test_masked_text_is_immutable() -> None:
    with pytest.raises(FrozenInstanceError):
        issue_masked_text("x").text = "y"  # type: ignore[misc]


def test_default_masker_masks_email(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "kb_core.masking.masker.get_settings",
        lambda: Settings(_env_file=None, database_url="postgresql://x"),  # type: ignore[call-arg]
    )
    clear_masker_cache()
    try:
        assert "<EMAIL_1>" in default_masker().mask("a@b.com").text
    finally:
        clear_masker_cache()


def test_fake_masker_numbers_emails_consistently() -> None:
    fm = FakeMasker()
    out = fm.mask("a@x.com wrote to b@y.org; cc a@x.com")
    assert out.text == "<EMAIL_1> wrote to <EMAIL_2>; cc <EMAIL_1>"
    assert isinstance(fm, Masker) and fm.inputs == ["a@x.com wrote to b@y.org; cc a@x.com"]


def test_replace_cannot_forge_masked_text() -> None:
    m = issue_masked_text("<EMAIL_1>")
    with pytest.raises(TypeError):
        dataclasses.replace(m, text="raw secret")
    assert m.text == "<EMAIL_1>"


def test_replace_dunder_is_refused() -> None:
    with pytest.raises(TypeError):
        issue_masked_text("<EMAIL_1>").__replace__(text="raw secret")


def test_copy_deepcopy_and_pickle_are_refused() -> None:
    m = issue_masked_text("<EMAIL_1>")
    with pytest.raises(TypeError):
        copy.copy(m)
    with pytest.raises(TypeError):
        copy.deepcopy(m)
    with pytest.raises(TypeError):
        pickle.dumps(m)


def test_a_token_cannot_be_passed_to_the_constructor() -> None:
    with pytest.raises(TypeError):
        MaskedText("raw", object())  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        MaskedText("raw", _token=object())  # type: ignore[call-arg]


def test_issued_masked_text_is_hashable_and_compares_by_text() -> None:
    assert hash(issue_masked_text("a")) == hash(issue_masked_text("a"))
    assert issue_masked_text("a") != issue_masked_text("b")
    assert "token" not in repr(issue_masked_text("a")).lower()
