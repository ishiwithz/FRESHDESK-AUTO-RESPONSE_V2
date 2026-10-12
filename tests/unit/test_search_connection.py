"""search() closes the connection it opened itself, also when masking fails (task 5 leftover)."""

from typing import Any
from unittest.mock import Mock

import pytest

import kb_core.search as search_module
from kb_core.config import Settings
from kb_core.masking import ClientPatternsError, MaskedText, MaskingUnavailableError
from tests.support.fake_ai import FakeAI


def _settings() -> Settings:
    return Settings(_env_file=None, database_url="postgresql://x")  # type: ignore[call-arg]


class BrokenMasker:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def mask(self, text: str) -> MaskedText:
        raise self.error


@pytest.mark.parametrize(
    "error", [MaskingUnavailableError("model missing"), ClientPatternsError("bad file")]
)
def test_search_closes_its_own_connection_when_masking_fails(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    conn = Mock()
    monkeypatch.setattr(search_module, "connect", lambda *a, **k: conn)
    ai = FakeAI()
    with pytest.raises(type(error)):
        search_module.search(
            "leave balance", None, None, masker=BrokenMasker(error), ai=ai, settings=_settings()
        )
    conn.close.assert_called_once_with()
    assert ai.embed_masked_inputs == []


def test_search_leaves_a_given_connection_open_when_masking_fails() -> None:
    conn: Any = Mock()
    with pytest.raises(MaskingUnavailableError):
        search_module.search(
            "leave balance",
            None,
            None,
            conn=conn,
            masker=BrokenMasker(MaskingUnavailableError("model missing")),
            ai=FakeAI(),
            settings=_settings(),
        )
    conn.close.assert_not_called()
