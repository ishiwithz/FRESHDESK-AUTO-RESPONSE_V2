"""Layer 3: per-client regular expressions for employee numbers. Synthetic patterns only."""

import re
from pathlib import Path

import pytest

from kb_core.masking import client_patterns
from kb_core.masking.engine import Span


def write(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "patterns.json"
    path.write_text(content, encoding="utf-8")
    return path


def test_client_pattern_file_and_bad_regex(tmp_path: Path) -> None:
    good = tmp_path / "p.json"
    good.write_text('{"42": ["EMP\\\\d{5}"]}')
    pats = client_patterns.load(good)
    assert [s.kind for s in client_patterns.find("id EMP12345 ok", pats[42])] == ["EMPLOYEE_ID"]
    bad = tmp_path / "b.json"
    bad.write_text('{"7": ["(unclosed"]}')
    with pytest.raises(ValueError, match=r"company 7.*pattern 0"):
        client_patterns.load(bad)


def test_none_and_a_missing_file_give_no_patterns(tmp_path: Path) -> None:
    assert client_patterns.load(None) == {}
    assert client_patterns.load(tmp_path / "absent.json") == {}


def test_patterns_are_compiled_per_company(tmp_path: Path) -> None:
    path = write(tmp_path, '{"42": ["EMP\\\\d{5}", "E-\\\\d{3}"], "7": ["X\\\\d+"]}')
    loaded = client_patterns.load(path)
    assert set(loaded) == {42, 7}
    assert all(isinstance(p, re.Pattern) for p in loaded[42])
    assert [p.pattern for p in loaded[42]] == [r"EMP\d{5}", r"E-\d{3}"]
    assert [p.pattern for p in loaded[7]] == [r"X\d+"]


def test_find_reports_every_match_of_every_pattern_as_employee_id() -> None:
    patterns = (re.compile(r"EMP\d{5}"), re.compile(r"E-\d{3}"))
    text = "EMP12345, E-987 and EMP00001"
    spans = client_patterns.find(text, patterns)
    assert sorted(spans, key=lambda s: s.start) == [
        Span(0, 8, "EMPLOYEE_ID", 3),
        Span(10, 15, "EMPLOYEE_ID", 3),
        Span(20, 28, "EMPLOYEE_ID", 3),
    ]


def test_find_with_no_patterns_or_no_match_is_empty() -> None:
    assert client_patterns.find("EMP12345", ()) == []
    assert client_patterns.find("nothing here", (re.compile(r"EMP\d{5}"),)) == []


def test_find_skips_empty_matches() -> None:
    assert client_patterns.find("abc", (re.compile(r"x*"),)) == []


def test_an_empty_file_object_gives_no_patterns(tmp_path: Path) -> None:
    assert client_patterns.load(write(tmp_path, "{}")) == {}


def test_a_company_with_no_patterns_is_kept_empty(tmp_path: Path) -> None:
    assert client_patterns.load(write(tmp_path, '{"5": []}')) == {5: ()}


def test_the_second_bad_pattern_is_named_by_its_index(tmp_path: Path) -> None:
    path = write(tmp_path, '{"42": ["ok\\\\d", "(also bad"]}')
    with pytest.raises(ValueError, match=r"company 42.*pattern 1"):
        client_patterns.load(path)


def test_the_error_message_does_not_repeat_the_regex_text(tmp_path: Path) -> None:
    path = write(tmp_path, '{"7": ["SECRETPATTERN(unclosed"]}')
    with pytest.raises(ValueError, match=r"company 7.*pattern 0") as caught:
        client_patterns.load(path)
    assert "SECRETPATTERN" not in str(caught.value)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "not valid JSON"),
        ("[]", "JSON object"),
        ('{"abc": ["x"]}', "company id 'abc'"),
        ('{"-1": ["x"]}', "company id '-1'"),
        ('{"42": "EMP"}', "company 42: expected a list"),
        ('{"42": ["x", 5]}', r"company 42: pattern 1 is not a string"),
        ('{"42": [""]}', r"company 42: pattern 0 is empty"),
        ('{"42": ["x"], "042": ["y"]}', "company 42 appears twice"),
    ],
)
def test_a_malformed_file_is_a_value_error(tmp_path: Path, content: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        client_patterns.load(write(tmp_path, content))


# a file that cannot be read (final re-review M11 gap)


def test_a_file_that_is_not_utf8_is_a_client_patterns_error(tmp_path: Path) -> None:
    path = tmp_path / "patterns.json"
    path.write_bytes(b'{"42": ["SECRET\xff\xfePATTERN"]}')
    with pytest.raises(client_patterns.ClientPatternsError, match="not UTF-8") as caught:
        client_patterns.load(path)
    message = str(caught.value)
    assert str(path) in message
    assert "SECRET" not in message and "PATTERN" not in message and "0xff" not in message


def test_an_unreadable_file_is_a_client_patterns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(tmp_path, '{"42": ["SECRETPATTERN"]}')

    def refuse(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "read_text", refuse)
    with pytest.raises(client_patterns.ClientPatternsError, match="cannot be read") as caught:
        client_patterns.load(path)
    message = str(caught.value)
    assert str(path) in message and "Permission denied" in message
    assert "SECRETPATTERN" not in message


def test_the_masker_build_passes_a_read_error_on_as_client_patterns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kb_core.config import Settings
    from kb_core.masking import ClientPatternsError
    from kb_core.masking.masker import _client_patterns_for

    path = tmp_path / "patterns.json"
    path.write_bytes(b"\xff\xfe{}")
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None, database_url="postgresql://x", masking_client_patterns_file=path
    )
    with pytest.raises(ClientPatternsError, match="not UTF-8"):
        _client_patterns_for(settings)
