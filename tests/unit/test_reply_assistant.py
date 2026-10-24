"""Reply assistant: fake Freshdesk (httpx.MockTransport), FakeAI, the real masker. All data is
synthetic."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from kb_core.config import Settings
from kb_core.masking import MaskedText, PiiMasker
from reply_assistant.desk import Desk, DeskError, TicketState
from reply_assistant.markdown import to_html
from reply_assistant.tickets import last_monday, week_window
from tests.support.fake_ai import FakeAI
from tests.support.reply_world import GOOD, World, answer, make_settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


def shown(desk: Desk, ticket_id: int) -> str:
    """The draft as the reviewer sees it: unmasked."""
    ticket = desk.tickets[ticket_id]
    assert ticket.prepared is not None and ticket.latest is not None
    return ticket.prepared.session.unmask(ticket.latest.masked_reply)


def test_week_window_is_monday_to_monday_in_colombo() -> None:
    start, end = week_window(date(2026, 10, 5), "Asia/Colombo")
    assert start == datetime(2026, 10, 4, 18, 30, tzinfo=UTC)
    assert end == datetime(2026, 10, 11, 18, 30, tzinfo=UTC)


@pytest.mark.parametrize("today", [date(2026, 10, 12), date(2026, 10, 18)])
def test_last_monday(today: date) -> None:
    assert last_monday(today) == date(2026, 10, 5)


def test_only_the_named_company_is_offered(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    assert [c.id for c in world.desk.companies()] == [77]
    with pytest.raises(DeskError):
        world.desk.fetch(78, date(2026, 10, 5))


def test_fetch_keeps_open_and_pending_of_the_week(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    assert sorted(world.desk.tickets) == [1, 2, 6]
    assert world.desk.tickets[6].state == "waiting_on_client"
    assert world.desk.tickets[1].state == "fetched"
    assert world.ai.call_count == 0  # Fetch never reaches the AI


def test_flow_masks_drafts_and_posts_once(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.replies.append(GOOD)  # the second ticket
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_all()
    assert world.desk.tickets[1].state == "ready" and world.desk.tickets[6].latest is None
    sent = [t.text for t, _ in world.ai.draft_inputs] + world.queries
    for text in sent:
        assert "Tharindu" not in text and "Abeywickrama" not in text
        assert "tharindu@example.com" not in text and "VIP" not in text
    assert [d.version for d in world.desk.tickets[1].drafts] == [1]
    note_id = world.desk.approve(1, shown(world.desk, 1))
    assert (
        world.desk.approve(1, shown(world.desk, 1)) == note_id
    )  # a second click never posts twice
    assert len(world.fd.notes) == 1
    note = world.fd.notes[0]
    assert note["private"] is True and note["ticket"] == 1
    assert "AI draft" not in note["body"] and "Tharindu" not in note["body"]
    assert "<p>Hi,</p>" in note["body"] and note["body"].endswith("<p>AI Auto Reply Agent</p>")
    audit = world.desk.audit_entries()
    assert [a["result"] for a in audit] == ["posted"] and audit[0]["note_id"] == note_id
    stored = (settings.reply_data_dir / "state.json").read_text(encoding="utf-8")
    stored += settings.reply_data_dir.joinpath("audit.jsonl").read_text(encoding="utf-8")
    assert "Tharindu" not in stored and "example.com" not in stored


def test_a_draft_echoing_ticket_data_is_blocked(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker, reply="Please call Tharindu Abeywickrama.")
    world.replies.append(GOOD)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    draft = world.desk.tickets[1].latest
    assert draft is not None and draft.blocked and draft.confidence == "low"
    with pytest.raises(DeskError):
        world.desk.approve(1, shown(world.desk, 1))
    assert world.fd.notes == []


def test_an_invented_placeholder_is_blocked(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker, reply="Please ask <PERSON_9> to check.")
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    latest = world.desk.tickets[1].latest
    assert latest is not None and latest.blocked


def test_grounding_drops_unknown_sections(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.ai = FakeAI(draft_result=lambda _t: answer(GOOD, sections=["made-up"]))
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    draft = world.desk.tickets[1].latest
    assert draft is not None and draft.sections == [] and draft.confidence == "check"


def test_malformed_json_twice_gives_no_usable_draft(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.ai = FakeAI(draft_result=lambda _t: "not json")
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    draft = world.desk.tickets[1].latest
    assert draft is not None and draft.blocked and len(world.ai.draft_inputs) == 2


def test_drafts_survive_a_restart_and_fetch(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    again = World(settings, masker)
    restored = again.desk.tickets[1]
    assert restored.latest is not None and restored.prepared is None
    again.desk.fetch(77, date(2026, 10, 5))
    assert again.desk.tickets[1].state == "ready" and again.desk.tickets[1].prepared


def test_a_stored_draft_with_a_dropped_field_still_loads() -> None:
    stored = {
        "id": 1,
        "company_id": 77,
        "subject_masked": "Leave balance",
        "status_name": "Open",
        "created_at": "2026-10-05T03:00:00+00:00",
        "drafts": [
            {
                "version": 1,
                "masked_reply": "Hi,\n\nPlease note X.\n\nAI Auto Reply Agent",
                "kind": "how_to",
                "confidence": "high",
                "sections": [],
                "asked": [],
                "notes": "",
                "input_tokens": 1,
                "output_tokens": 1,
                "cost_usd": None,
                "comment": "Reviewer's comment:\nshorter",  # the field this task removed
            }
        ],
    }
    loaded = TicketState.load(stored)
    assert loaded.latest is not None and loaded.latest.version == 1


def test_markdown_is_escaped() -> None:
    html = to_html("Hi <b>x</b>,\n\n1. Go to **Leave**\n2. Save\n\n- a")
    assert "&lt;b&gt;" in html and "<strong>Leave</strong>" in html
    assert "<ol><li>" in html and "<ul><li>a</li></ul>" in html


def test_only_the_note_post_writes_to_freshdesk() -> None:
    root = Path(__file__).resolve().parents[2]
    writes = re.compile(r"\.(post|put|patch|delete)\(|method=\"(POST|PUT|PATCH|DELETE)\"")
    for package in ("reply_assistant", "ticket_ingestor", "kb_core", "guide_ingestor"):
        for path in (root / package).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            found = writes.findall(text)
            if path.name == "freshdesk.py" and package == "reply_assistant":
                assert len(found) == 1 and '"private": True' in text
            elif package != "reply_assistant" or path.name != "web.py":
                assert not found, path


def test_masked_text_only_reaches_the_ai(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    assert all(isinstance(t, MaskedText) for t, _ in world.ai.draft_inputs)


def test_a_demo_ticket_is_masked_drafted_and_never_posted(
    settings: Settings, masker: PiiMasker
) -> None:
    world = World(settings, masker)
    ticket_id = world.desk.add_demo(
        "Leave balance wrong",
        "Hi, my leave balance is wrong. Thanks, Tharindu Abeywickrama",
        "Tharindu Abeywickrama",
        "tharindu@example.com",
        ("screen.png",),
    )
    ticket = world.desk.tickets[ticket_id]
    assert ticket_id < 0 and ticket.demo and ticket.state == "ready"
    sent = world.ai.draft_inputs[0][0].text
    assert "Tharindu" not in sent and "screen.png" not in sent
    assert world.desk.approve(ticket_id, shown(world.desk, ticket_id)) is None
    assert ticket.state == "reviewed_demo" and world.fd.requests == []
    stored = (settings.reply_data_dir / "state.json").read_text(encoding="utf-8")
    assert "Tharindu" not in stored and str(ticket_id) not in stored


def test_a_demo_ticket_needs_a_description(settings: Settings, masker: PiiMasker) -> None:
    with pytest.raises(DeskError):
        World(settings, masker).desk.add_demo("Title only", "  ")
