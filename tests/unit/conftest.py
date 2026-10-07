from __future__ import annotations

from pathlib import Path

import pytest

from kb_core.config import Settings


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Remove every Settings env var and run from an empty directory (no stray .env)."""
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.chdir(tmp_path)
