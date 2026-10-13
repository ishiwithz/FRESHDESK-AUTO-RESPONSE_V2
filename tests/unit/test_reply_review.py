"""The review flow: edit and approve, reject with a reason and a reply, ratings, the reviews log and
the version 2 state file (all data synthetic)."""

from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from kb_core.config import Settings
from kb_core.masking import PiiMasker
from reply_assistant.desk import (
    RATINGS,
    STATE_VERSION,
    Desk,
    DeskError,
    TicketState,
    has_content,
    normalise_text,
)
from reply_assistant.freshdesk import FreshdeskClient
from tests.support.reply_world import GOOD, World, make_settings

SIGNED = "Hi,\n\nPlease check Leave Entitlement.\n\nAI Auto Reply Agent"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


def shown(desk: Desk, ticket_id: int) -> str:
    """The draft as the reviewer sees it: unmasked."""
    ticket = desk.tickets[ticket_id]
    assert ticket.prepared is not None and ticket.latest is not None
    return ticket.prepared.session.unmask(ticket.latest.masked_reply)


def drafted(settings: Settings, masker: PiiMasker, reply: str = GOOD) -> tuple[World, str]:
    """A world with live ticket 1 fetched and drafted, and the text the reviewer sees."""
    world = World(settings, masker, reply=reply)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    return world, shown(world.desk, 1)


def stored_text(settings: Settings) -> str:
    files = [
        settings.reply_data_dir / name for name in ("state.json", "reviews.jsonl", "audit.jsonl")
    ]
    return "".join(f.read_text(encoding="utf-8") for f in files if f.is_file())


def test_unchanged_draft_with_crlf_is_approved_as_is(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker)
    note_id = world.desk.approve(1, text.replace("\n", "\r\n") + "  \r\n")
    assert note_id == 4001
    assert world.desk.tickets[1].rating == "approved_as_is"
    assert world.fd.notes[0]["private"] is True
    body = world.fd.notes[0]["body"]
    assert body.startswith("<p>Hi,</p>") and "AI Auto Reply Agent" in body
    assert "AI draft" not in body  # the old label line is gone
    assert [e["rating"] for e in world.desk.review_entries()] == ["approved_as_is"]


def test_edited_draft_is_approved_with_edits_and_posts_the_edit(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    world.desk.approve(1, text.replace("Leave Entitlement", "Leave Entitlement screen"))
    assert world.desk.tickets[1].rating == "approved_with_edits"
    assert "Leave Entitlement screen" in world.fd.notes[0]["body"]


def test_reject_posts_the_reviewers_reply_with_the_reason_masked(
    settings: Settings, masker: PiiMasker
) -> None:
    world, _ = drafted(settings, masker)
    world.desk.reject(
        1, "Wrong module for Tharindu Abeywickrama", "Hi,\n\nPlease use Payroll > Payslip."
    )
    ticket = world.desk.tickets[1]
    assert ticket.rating == "rejected" and ticket.state == "posted"
    assert "Payroll &gt; Payslip" in world.fd.notes[0]["body"]
    assert world.fd.notes[0]["private"] is True
    assert ticket.reason_masked is not None and "<PERSON_1>" in ticket.reason_masked
    for name in ("state.json", "reviews.jsonl", "audit.jsonl"):
        assert (settings.reply_data_dir / name).is_file()
    assert "Tharindu" not in stored_text(settings)
    assert world.desk.review_entries()[0]["reason_masked"] == ticket.reason_masked


@pytest.mark.parametrize(("reason", "reply"), [("", "Hi,\n\nx"), ("bad", ""), ("  ", "  ")])
def test_reject_needs_reason_and_reply(
    settings: Settings, masker: PiiMasker, reason: str, reply: str
) -> None:
    world, _ = drafted(settings, masker)
    with pytest.raises(DeskError):
        world.desk.reject(1, reason, reply)
    assert world.fd.notes == [] and world.desk.tickets[1].state == "ready"


def test_approve_needs_text(settings: Settings, masker: PiiMasker) -> None:
    world, _ = drafted(settings, masker)
    with pytest.raises(DeskError):
        world.desk.approve(1, " \r\n ")
    assert world.fd.notes == []


def test_second_review_never_posts_again(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker)
    first = world.desk.approve(1, text)
    assert world.desk.approve(1, text) == first
    with pytest.raises(DeskError):
        world.desk.reject(1, "late", "Hi,\n\nx")
    assert len(world.fd.notes) == 1 and len(world.desk.review_entries()) == 1


def test_a_second_click_during_the_post_never_posts_twice(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    entered, release = threading.Event(), threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        entered.set()
        assert release.wait(10)
        return world.fd(request)

    world.desk._freshdesk = lambda: FreshdeskClient(  # the first post is held open
        settings, transport=httpx.MockTransport(slow), pace=False
    )
    first: list[Any] = []
    worker = threading.Thread(target=lambda: first.append(world.desk.approve(1, text)))
    worker.start()
    assert entered.wait(10)
    assert world.desk.tickets[1].state == "posting"
    with pytest.raises(DeskError):
        world.desk.approve(1, text)
    with pytest.raises(DeskError):
        world.desk.reject(1, "late", "Hi,\n\nx")
    with pytest.raises(DeskError):
        world.desk.draft_one(1)
    release.set()
    worker.join(10)
    assert first == [4001] and len(world.fd.notes) == 1
    assert world.desk.tickets[1].state == "posted" and len(world.desk.review_entries()) == 1


def test_blocked_draft_must_be_edited_or_rejected(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker, reply="Please call Tharindu Abeywickrama.")
    latest = world.desk.tickets[1].latest
    assert latest is not None and latest.blocked and "edit or reject it" in latest.blocked
    with pytest.raises(DeskError, match="Edit the draft or reject it"):
        world.desk.approve(1, text)  # unchanged
    assert world.fd.notes == []
    world.desk.approve(1, SIGNED)
    assert world.desk.tickets[1].rating == "approved_with_edits"


def test_a_blocked_draft_can_be_rejected(settings: Settings, masker: PiiMasker) -> None:
    world, _ = drafted(settings, masker, reply="Please ask <PERSON_9> to check.")
    world.desk.reject(1, "invented a person", SIGNED)
    assert world.desk.tickets[1].rating == "rejected" and len(world.fd.notes) == 1


SKELETON = "Hi,\n\n\n\nAI Auto Reply Agent"  # what the page offers for an unusable draft
NO_CONTENT = "between the greeting and the signature"


def test_the_empty_format_is_not_a_reply_to_post(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker, reply="Hello,\n")  # the model wrote no body
    ticket = world.desk.tickets[1]
    assert text == "" and ticket.latest is not None and ticket.latest.blocked == "no usable draft"
    with pytest.raises(DeskError, match=NO_CONTENT):
        world.desk.approve(1, SKELETON)  # an untouched Approve
    assert world.fd.notes == [] and world.desk.review_entries() == []
    assert ticket.state == "ready" and ticket.rating is None and ticket.pending_text is None
    world.desk.approve(1, SKELETON.replace("\n\n\n\n", "\n\nPlease open Payslip.\n\n"))
    assert ticket.rating == "approved_with_edits" and len(world.fd.notes) == 1
    assert [e["rating"] for e in world.desk.review_entries()] == ["approved_with_edits"]


@pytest.mark.parametrize(
    "text",
    [
        "Hi,\n\nAI Auto Reply Agent",
        "Hi,",
        "AI Auto Reply Agent",
        "Hi,\r\n \r\n\r\nAI Auto Reply Agent  \r\n",
    ],
)
def test_approve_refuses_a_reply_with_only_the_fixed_format(
    settings: Settings, masker: PiiMasker, text: str
) -> None:
    world, _ = drafted(settings, masker)
    with pytest.raises(DeskError, match=NO_CONTENT):
        world.desk.approve(1, text)
    assert world.fd.notes == [] and world.desk.review_entries() == []
    assert world.desk.tickets[1].state == "ready" and world.desk.tickets[1].rating is None


@pytest.mark.parametrize("reply", ["Hi,", "Hi,\r\n\r\n", SKELETON, "AI Auto Reply Agent"])
def test_reject_refuses_a_reply_with_only_the_fixed_format(
    settings: Settings, masker: PiiMasker, reply: str
) -> None:
    world, _ = drafted(settings, masker)
    with pytest.raises(DeskError, match=NO_CONTENT):
        world.desk.reject(1, "wrong", reply)
    assert world.fd.notes == [] and world.desk.review_entries() == []
    assert world.desk.tickets[1].state == "ready" and world.desk.tickets[1].reason_masked is None


def test_the_format_check_never_hides_the_reviewed_answers(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    note_id = world.desk.approve(1, text)
    assert world.desk.approve(1, "Hi,") == note_id  # a second click still gets the note id
    with pytest.raises(DeskError, match="Already reviewed"):
        world.desk.reject(1, "late", "Hi,")
    assert len(world.fd.notes) == 1
    world.replies.append(GOOD)
    world.desk.draft_one(2)
    world.fd.fail_notes = True
    with pytest.raises(DeskError):
        world.desk.approve(2, shown(world.desk, 2))
    assert world.desk.tickets[2].state == "post_failed"
    with pytest.raises(DeskError, match="Retry post"):
        world.desk.approve(2, "Hi,")
    with pytest.raises(DeskError, match="Retry post"):
        world.desk.reject(2, "late", "Hi,")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hi,\n\nPlease check Payslip.\n\nAI Auto Reply Agent", True),
        ("Hi,\n\nAI Auto Reply Agent", False),
        ("Hi,", False),
        ("AI Auto Reply Agent", False),
        ("", False),
        ("Hi,\n\nHi,", True),  # only the first line is the greeting
        ("Hello,\n\nAI Auto Reply Agent", True),  # any other first line is content
        ("Please check Payslip.", True),
        ("Hi,\n\nAI Auto Reply Agent\n\nThanks", True),  # the signature is dropped only when last
    ],
)
def test_has_content(text: str, expected: bool) -> None:
    assert has_content(text) is expected


def test_text_with_a_placeholder_is_refused(settings: Settings, masker: PiiMasker) -> None:
    world, _ = drafted(settings, masker)
    with pytest.raises(DeskError):
        world.desk.approve(1, "Hi <PERSON_1>,\n\nx")  # issued for the requester
    with pytest.raises(DeskError):
        world.desk.approve(1, "Hi <PERSON_7>,\n\nx")  # never issued
    with pytest.raises(DeskError):
        world.desk.reject(1, "r", "Hi [PERSON_2],\n\nx")
    assert world.fd.notes == [] and world.desk.tickets[1].state == "ready"


def test_failed_post_keeps_review_and_retry_posts_once(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    edited = text.replace("Leave Entitlement", "Leave Entitlement screen")
    world.fd.fail_notes = True
    with pytest.raises(DeskError):
        world.desk.approve(1, edited)
    ticket = world.desk.tickets[1]
    assert ticket.state == "post_failed" and world.desk.review_entries() == []
    assert ticket.rating == "approved_with_edits"
    with pytest.raises(DeskError):  # a failed post is retried, not reviewed again
        world.desk.approve(1, edited)
    world.fd.fail_notes = False
    note_id = world.desk.retry_post(1)
    assert note_id == 4001 and "Leave Entitlement screen" in world.fd.notes[0]["body"]
    assert ticket.rating == "approved_with_edits" and ticket.state == "posted"
    assert world.desk.retry_post(1) == note_id  # a second click posts nothing
    assert len(world.fd.notes) == 1 and len(world.desk.review_entries()) == 1
    audit = world.desk.audit_entries()
    assert [a["result"] for a in audit] == ["failed", "posted"]
    assert {a["rating"] for a in audit} == {"approved_with_edits"}
    assert ticket.pending_text is None


def test_retry_needs_a_failed_post(settings: Settings, masker: PiiMasker) -> None:
    world, _ = drafted(settings, masker)
    with pytest.raises(DeskError):
        world.desk.retry_post(1)
    assert world.fd.notes == []


def test_retry_after_a_restart_sets_the_ticket_back_to_ready(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    world.fd.fail_notes = True
    with pytest.raises(DeskError):
        world.desk.approve(1, text)
    again = World(settings, masker)  # the text of the review lived in memory only
    restored = again.desk.tickets[1]
    assert restored.state == "post_failed" and restored.pending_text is None
    with pytest.raises(DeskError, match="Check the ticket in Freshdesk for the note"):
        again.desk.retry_post(1)
    assert restored.state == "ready" and restored.rating is None and restored.final_masked is None
    assert again.fd.notes == []


def test_a_post_that_was_running_at_a_restart_is_a_failed_post() -> None:
    stored = {
        "id": 1,
        "company_id": 77,
        "subject_masked": "Leave",
        "status_name": "Open",
        "created_at": "2026-10-05T03:00:00+00:00",
        "state": "posting",
        "rating": "approved_as_is",
    }
    loaded = TicketState.load(stored)
    assert loaded.state == "post_failed" and loaded.pending_text is None


def test_pending_text_is_never_stored(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker)
    world.fd.fail_notes = True
    with pytest.raises(DeskError):
        world.desk.approve(1, text + "\n\nTharindu Abeywickrama will call you.")
    ticket = world.desk.tickets[1]
    assert ticket.pending_text and "Tharindu" in ticket.pending_text  # in memory, to be retried
    assert "pending_text" not in ticket.stored()
    assert ticket.final_masked and "Tharindu" not in ticket.final_masked
    assert "Tharindu" not in stored_text(settings)


def test_demo_ticket_is_reviewed_like_a_live_one_but_never_posted(
    settings: Settings, masker: PiiMasker
) -> None:
    world = World(settings, masker)
    desk = world.desk
    tid = desk.add_demo("Leave", "My leave balance is wrong.", "Nadeesha Kumarage")
    edited = shown(desk, tid).replace("Leave Entitlement", "Leave Entitlement screen")
    assert desk.approve(tid, edited) is None
    assert desk.tickets[tid].state == "reviewed_demo"
    assert desk.tickets[tid].rating == "approved_with_edits"
    assert world.fd.requests == [] and desk.review_entries()[0]["demo"] is True
    assert desk.approve(tid, edited) is None  # a second click only repeats the answer
    world.replies.append(GOOD)
    tid2 = desk.add_demo("Payslip", "Payslip is blank.")
    desk.reject(tid2, "not covered", "Hi,\n\nWe will check.")
    with pytest.raises(DeskError):
        desk.reject(tid2, "again", "Hi,\n\nWe will check.")
    acc = desk.accuracy()
    assert acc["demo"]["reviewed"] == 2 and acc["live"]["reviewed"] == 0
    assert acc["live"]["shares"] == {}
    assert world.fd.requests == [] and len(desk.review_entries()) == 2
    assert desk.counters()["reviewed_demo"] == 2 and desk.counters()["reviewed"] == 0


def test_review_lines_hold_masked_text_and_the_draft_facts(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    world.desk.approve(1, text)
    entry = world.desk.review_entries()[0]
    assert list(entry) == [
        "at",
        "ticket_id",
        "demo",
        "rating",
        "draft_version",
        "kind",
        "confidence",
        "reason_masked",
        "note_id",
        "cost_usd",
    ]
    assert entry["ticket_id"] == 1 and entry["demo"] is False and entry["note_id"] == 4001
    assert entry["draft_version"] == 1 and entry["kind"] == "how_to"
    assert entry["reason_masked"] is None and entry["rating"] in RATINGS
    assert "Tharindu" not in stored_text(settings)


def test_final_text_is_stored_masked(settings: Settings, masker: PiiMasker) -> None:
    world, _ = drafted(settings, masker)
    world.desk.reject(
        1, "wrong", "Hi,\n\nTharindu Abeywickrama, use Payslip.\n\nAI Auto Reply Agent"
    )
    final = world.desk.tickets[1].final_masked
    assert final is not None and "<PERSON_1>" in final and "Tharindu" not in final
    assert "Tharindu Abeywickrama, use Payslip" in world.fd.notes[0]["body"]  # the note is real
    assert "Tharindu" not in stored_text(settings)


def test_accuracy_shares_count_live_reviews(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.replies.append(GOOD)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_all()
    world.desk.approve(1, shown(world.desk, 1))
    world.desk.reject(2, "wrong module", "Hi,\n\nUse Payslip.")
    live = world.desk.accuracy()["live"]
    assert live["reviewed"] == 2 and live["approved_as_is"] == 1 and live["rejected"] == 1
    assert live["approved_with_edits"] == 0
    assert live["shares"] == {"approved_as_is": 0.5, "approved_with_edits": 0.0, "rejected": 0.5}
    assert world.desk.accuracy()["demo"]["reviewed"] == 0
    counters = world.desk.counters()
    assert counters["reviewed"] == 2 and counters["posted"] == 2
    assert not {"rejected", "approved_demo", "ratings"} & set(counters)


def test_old_state_file_is_set_aside(settings: Settings, masker: PiiMasker) -> None:
    settings.reply_data_dir.mkdir(parents=True)
    (settings.reply_data_dir / "state.v1.json").write_text("older still")
    (settings.reply_data_dir / "state.json").write_text('{"tickets": [{"id": 1, "rejections": 2}]}')
    desk = World(settings, masker).desk
    assert desk.tickets == {}
    assert not (settings.reply_data_dir / "state.json").exists()
    assert '"rejections": 2' in (settings.reply_data_dir / "state.v1.json").read_text()


def test_a_damaged_state_file_is_set_aside_too(settings: Settings, masker: PiiMasker) -> None:
    settings.reply_data_dir.mkdir(parents=True)
    (settings.reply_data_dir / "state.json").write_text("{not json")
    assert World(settings, masker).desk.tickets == {}
    assert (settings.reply_data_dir / "state.v1.json").is_file()


def test_state_file_is_written_as_version_2(settings: Settings, masker: PiiMasker) -> None:
    world, _ = drafted(settings, masker)
    saved = (settings.reply_data_dir / "state.json").read_text(encoding="utf-8")
    assert f'"version": {STATE_VERSION}' in saved and STATE_VERSION == 2
    assert not (settings.reply_data_dir / "state.v1.json").exists()
    assert World(settings, masker).desk.tickets[1].latest == world.desk.tickets[1].latest


def test_reviews_survive_a_restart(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker)
    world.desk.approve(1, text)
    again = World(settings, masker)
    assert again.desk.accuracy()["live"]["reviewed"] == 1
    assert again.desk.tickets[1].rating == "approved_as_is"
    assert again.desk.tickets[1].state == "posted" and again.desk.tickets[1].note_id == 4001
    assert again.desk.approve(1, text) == 4001 and again.fd.notes == []


def test_draft_again_is_allowed_until_a_review(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker)
    world.replies.append("Please open **Payslip**.")
    world.desk.draft_one(1)  # from ready
    latest = world.desk.tickets[1].latest
    assert latest is not None and "Payslip" in latest.masked_reply
    world.desk.approve(1, shown(world.desk, 1))
    with pytest.raises(DeskError):
        world.desk.draft_one(1)
    assert text != shown(world.desk, 1) and len(world.fd.notes) == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a\r\nb", "a\nb"),
        ("a  \r\nb \t\n", "a\nb"),
        ("  \n a \n\n b  \n  ", "a\n\n b"),
        ("", ""),
        ("\r\n  \r\n", ""),
    ],
)
def test_normalise_text(text: str, expected: str) -> None:
    assert normalise_text(text) == expected


def stored_ticket_state(settings: Settings, ticket_id: int) -> str:
    saved = json.loads((settings.reply_data_dir / "state.json").read_text(encoding="utf-8"))
    return next(t["state"] for t in saved["tickets"] if t["id"] == ticket_id)


def watch_posts(world: World, settings: Settings, seen: list[str]) -> None:
    """Record the stored state of ticket 1 at the moment each note POST reaches Freshdesk."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen.append(stored_ticket_state(settings, 1))
        return world.fd(request)

    world.desk._freshdesk = lambda: FreshdeskClient(
        settings, transport=httpx.MockTransport(handler), pace=False
    )


def test_posting_is_on_disk_before_the_note_is_sent(settings: Settings, masker: PiiMasker) -> None:
    world, text = drafted(settings, masker)
    seen: list[str] = []
    watch_posts(world, settings, seen)
    world.desk.approve(1, text)
    assert seen == ["posting"] and stored_ticket_state(settings, 1) == "posted"


def test_a_retry_saves_posting_before_the_note_is_sent(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    world.fd.fail_notes = True
    with pytest.raises(DeskError):
        world.desk.approve(1, text)
    assert stored_ticket_state(settings, 1) == "post_failed"
    world.fd.fail_notes = False
    seen: list[str] = []
    watch_posts(world, settings, seen)
    world.desk.retry_post(1)
    assert seen == ["posting"] and stored_ticket_state(settings, 1) == "posted"


def test_a_restart_during_the_post_never_allows_a_second_note(
    settings: Settings, masker: PiiMasker
) -> None:
    world, text = drafted(settings, masker)
    entered, release = threading.Event(), threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        entered.set()
        assert release.wait(10)
        return world.fd(request)

    world.desk._freshdesk = lambda: FreshdeskClient(
        settings, transport=httpx.MockTransport(slow), pace=False
    )
    worker = threading.Thread(target=lambda: world.desk.approve(1, text))
    worker.start()
    assert entered.wait(10)
    assert stored_ticket_state(settings, 1) == "posting"
    again = World(settings, masker)  # the portal stops here and starts again
    restored = again.desk.tickets[1]
    assert restored.state == "post_failed" and restored.error == "interrupted by a restart"
    with pytest.raises(DeskError):
        again.desk.approve(1, text)
    with pytest.raises(DeskError, match="Check the ticket in Freshdesk"):
        again.desk.retry_post(1)
    assert again.fd.notes == []
    release.set()
    worker.join(10)
    assert len(world.fd.notes) == 1


def v1_ticket(ticket_id: int, state: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": ticket_id,
        "company_id": 77,
        "subject_masked": f"Leave balance wrong for <PERSON_1> ({ticket_id})",
        "status_name": "Open",
        "created_at": "2026-10-05T03:00:00+00:00",
        "state": state,
        "source_hash": "abc",
        "rejections": 1,
        "rating": "usable",
        "drafts": [],
        **extra,
    }


def write_v1(settings: Settings, tickets: list[Any]) -> None:
    settings.reply_data_dir.mkdir(parents=True, exist_ok=True)
    old = {"company_id": 77, "week": "2026-10-05", "tickets": tickets}
    (settings.reply_data_dir / "state.json").write_text(json.dumps(old), encoding="utf-8")


def test_notes_the_demo_version_posted_are_carried_over(
    settings: Settings, masker: PiiMasker
) -> None:
    write_v1(
        settings,
        [
            v1_ticket(1, "posted", note_id=4001, posted_version=2),
            v1_ticket(2, "ready"),
        ],
    )
    world = World(settings, masker)
    assert (settings.reply_data_dir / "state.v1.json").is_file()
    assert sorted(world.desk.tickets) == [1]
    carried = world.desk.tickets[1]
    assert carried.state == "posted" and carried.note_id == 4001 and carried.posted_version == 2
    assert carried.drafts == [] and carried.rating is None and carried.source_hash == "abc"
    assert world.desk.review_entries() == [] and world.desk.accuracy()["live"]["reviewed"] == 0
    assert stored_ticket_state(settings, 1) == "posted"  # saved at once, as version 2
    assert sorted(World(settings, masker).desk.tickets) == [1]  # and it survives another restart


def test_a_carried_over_ticket_is_not_posted_again_after_a_fetch(
    settings: Settings, masker: PiiMasker
) -> None:
    write_v1(settings, [v1_ticket(1, "posted", note_id=4001, posted_version=1)])
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    assert sorted(world.desk.tickets) == [1, 2, 6]
    ticket = world.desk.tickets[1]
    assert ticket.prepared is not None and ticket.state == "posted"
    assert world.desk.approve(1, "Hi,\n\nAnother reply.") == 4001
    with pytest.raises(DeskError):
        world.desk.reject(1, "late", "Hi,\n\nx")
    with pytest.raises(DeskError):
        world.desk.draft_one(1)
    assert world.fd.notes == [] and world.desk.review_entries() == []


def test_a_carried_over_ticket_stays_when_a_fetch_does_not_list_it(
    settings: Settings, masker: PiiMasker
) -> None:
    write_v1(settings, [v1_ticket(9, "posted", note_id=4009, posted_version=1)])
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    assert sorted(world.desk.tickets) == [1, 2, 6, 9]
    assert world.desk.tickets[9].state == "posted"


@pytest.mark.parametrize(
    "bad",
    [
        "not a ticket",
        {"id": 3, "state": "posted"},  # no note id and no other field
        v1_ticket(4, "posted"),  # posted, but no note id
        v1_ticket(5, "posted", note_id=None),
        v1_ticket(6, "post_failed", note_id=4006),  # not posted
        {**v1_ticket(7, "posted", note_id=4007), "company_id": None},
        {k: v for k, v in v1_ticket(8, "posted", note_id=4008).items() if k != "created_at"},
    ],
)
def test_a_version_1_ticket_that_is_not_a_complete_posted_one_is_dropped(
    settings: Settings, masker: PiiMasker, bad: Any
) -> None:
    write_v1(settings, [bad, v1_ticket(1, "posted", note_id=4001)])
    assert sorted(World(settings, masker).desk.tickets) == [1]


def test_a_version_1_file_without_a_ticket_list_is_set_aside(
    settings: Settings, masker: PiiMasker
) -> None:
    settings.reply_data_dir.mkdir(parents=True)
    (settings.reply_data_dir / "state.json").write_text('{"tickets": "none"}', encoding="utf-8")
    assert World(settings, masker).desk.tickets == {}
    assert (settings.reply_data_dir / "state.v1.json").is_file()
