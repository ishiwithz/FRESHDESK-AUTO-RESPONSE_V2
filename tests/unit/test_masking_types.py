from dataclasses import FrozenInstanceError

import pytest

from kb_core.masking import (
    MaskedText,
    Masker,
    MaskingUnavailableError,
    default_masker,
    issue_masked_text,
)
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


def test_default_masker_refuses_until_phase_3() -> None:
    with pytest.raises(MaskingUnavailableError, match="Phase 3"):
        default_masker().mask("leave balance")


def test_fake_masker_numbers_emails_consistently() -> None:
    fm = FakeMasker()
    out = fm.mask("a@x.com wrote to b@y.org; cc a@x.com")
    assert out.text == "<EMAIL_1> wrote to <EMAIL_2>; cc <EMAIL_1>"
    assert isinstance(fm, Masker) and fm.inputs == ["a@x.com wrote to b@y.org; cc a@x.com"]
