from __future__ import annotations

from pathlib import Path

import pytest

from kb_core.config import Settings
from kb_core.masking.allowlist import Allowlist, file_terms
from kb_core.masking.masker import PiiMasker


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Remove every Settings env var and run from an empty directory (no stray .env)."""
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture(scope="session")
def name_analyzer() -> object:
    """Presidio + spaCy `en_core_web_lg`, loaded once per test run (about 5 s and 1 GB).

    `names.analyzer()` is cached per process, so every test that finds names shares this one.
    """
    from kb_core.masking import names

    return names.analyzer()


@pytest.fixture
def masker(name_analyzer: object) -> PiiMasker:
    """The real masker with the hand-kept allow-list and three extra screen terms."""
    terms = [*file_terms(), "Leave Balance", "Grace Period", "Cost Centre"]
    return PiiMasker(Allowlist.from_terms(terms))
