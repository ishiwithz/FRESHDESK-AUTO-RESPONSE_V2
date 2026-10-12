import copy
import dataclasses
import pickle
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path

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

REPO = Path(__file__).resolve().parents[2]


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


# several masked parts in one prompt (final review M6)


def test_join_masked_joins_masked_parts_into_one_masked_text() -> None:
    from kb_core.masking import join_masked

    joined = join_masked("\n\n---\n\n", [issue_masked_text("a <EMAIL_1>"), issue_masked_text("b")])
    assert isinstance(joined, MaskedText) and joined.text == "a <EMAIL_1>\n\n---\n\nb"
    assert join_masked(" ", []).text == ""


def test_join_masked_takes_masked_parts_only() -> None:
    from kb_core.masking import join_masked

    with pytest.raises(TypeError, match="MaskedText"):
        join_masked(" ", [issue_masked_text("a"), "raw ticket text"])  # type: ignore[list-item]


@pytest.mark.parametrize("sep", ["Nimal Perera", "\n077 ", "x"])
def test_join_masked_refuses_a_separator_with_letters_or_digits(sep: str) -> None:
    from kb_core.masking import join_masked

    with pytest.raises(ValueError, match="separator"):
        join_masked(sep, [issue_masked_text("a"), issue_masked_text("b")])


def _ruff_tid251(code: str, path: str) -> subprocess.CompletedProcess[str]:
    """ruff's TID251 check of `code` as if it were the file at `path`; nothing is written."""
    return subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--no-cache", "--select", "TID251",
         "--stdin-filename", path, "-"],
        input=code, cwd=REPO, capture_output=True, text=True, check=False,
    )  # fmt: skip


@pytest.mark.parametrize(
    "code",
    [
        "from kb_core.masking import issue_masked_text\n\nissue_masked_text('x')\n",
        "from kb_core.masking.types import issue_masked_text\n\nissue_masked_text('x')\n",
        "from kb_core.masking.masker import issue_masked_text\n\nissue_masked_text('x')\n",
        "import kb_core.masking.masker as m\n\nm.issue_masked_text('x')\n",
        "import kb_core.masking as km\n\nkm.issue_masked_text('x')\n",
    ],
)
def test_ruff_bans_issue_masked_text_outside_the_masking_package(code: str) -> None:
    done = _ruff_tid251(code, "reply_assistant/draft.py")
    assert done.returncode == 1 and "TID251" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("path", ["kb_core/masking/extra.py", "tests/unit/test_extra.py"])
def test_ruff_allows_issue_masked_text_inside_masking_and_tests(path: str) -> None:
    code = "from kb_core.masking.masker import issue_masked_text\n\nissue_masked_text('x')\n"
    done = _ruff_tid251(code, path)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_ban_check_writes_nothing_into_the_repo() -> None:
    before = {p.name for p in REPO.iterdir()}
    _ruff_tid251("from kb_core.masking import issue_masked_text\n", "reply_assistant/draft.py")
    assert {p.name for p in REPO.iterdir()} == before
