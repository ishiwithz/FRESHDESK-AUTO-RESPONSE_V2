"""The fixed draft format: Hi, / body / AI Auto Reply Agent (all data synthetic)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from kb_core.config import Settings
from kb_core.masking import PiiMasker
from reply_assistant.drafting import PROMPT_FILE, format_reply
from tests.support.reply_world import GOOD, World, make_settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("Please note X.", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
        ("Hi <PERSON_1>,\n\nPlease note X.", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
        (
            "Hello team,\nPlease note X.\n\nBest regards,\nAI Auto Reply Agent",
            "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent",
        ),
        ("Please note X.\n\nThank you.", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
        ("  \n Please note X. \n", "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent"),
    ],
)
def test_format_reply_wraps_the_body(body: str, expected: str) -> None:
    assert format_reply(body) == expected


def test_a_draft_uses_the_fixed_format(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    latest = world.desk.tickets[1].latest
    assert latest is not None
    assert latest.masked_reply == f"Hi,\n\n{GOOD}\n\nAI Auto Reply Agent"


def test_the_prompt_asks_for_the_body_only() -> None:
    text = PROMPT_FILE.read_text(encoding="utf-8")
    assert "Hi <PERSON" not in text and "previous draft" not in text.lower()
    assert "no greeting" in text.lower() and "no sign-off" in text.lower()
