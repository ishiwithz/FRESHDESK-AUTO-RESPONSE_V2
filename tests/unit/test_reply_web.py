"""The review page and its routes: edit box, reject form, retry, accuracy line and reviews.csv
(all data synthetic)."""

from __future__ import annotations

import csv
import html
import io
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from kb_core.config import Settings
from kb_core.masking import PiiMasker
from reply_assistant.desk import Desk, State
from reply_assistant.web import REVIEW_COLUMNS, create_app, percent, safe_cell
from tests.support.reply_world import GOOD, World, make_settings

ORIGIN = {"origin": "http://127.0.0.1:8090"}
POSTED = "Reviewed → Posted ✓"
DEMO_DONE = "Reviewed (demo, not posted)"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@dataclass
class Portal:
    world: World
    client: TestClient
    token: str

    def page(self, ticket: int | None = None) -> str:
        return self.client.get("/" if ticket is None else f"/?ticket={ticket}").text

    def post(self, path: str, *, follow: bool = False, **data: str) -> Response:
        return self.client.post(
            path, data={"csrf": self.token, **data}, headers=ORIGIN, follow_redirects=follow
        )


def open_portal(world: World) -> Portal:
    client = TestClient(create_app(world.desk, port=8090))
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/").text)
    assert token
    return Portal(world, client, token[1])


def drafted_portal(settings: Settings, masker: PiiMasker, *replies: str) -> Portal:
    """Live tickets 1 and 2 fetched and drafted (waiting ticket 6 has no draft)."""
    first, *rest = replies or (GOOD, GOOD)
    world = World(settings, masker, reply=first)
    world.replies.extend(rest or [GOOD])
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_all()
    return open_portal(world)


@pytest.fixture
def portal(settings: Settings, masker: PiiMasker) -> Portal:
    return drafted_portal(settings, masker)


def shown(desk: Desk, ticket_id: int) -> str:
    """The draft as the reviewer sees it: unmasked."""
    ticket = desk.tickets[ticket_id]
    assert ticket.prepared is not None and ticket.latest is not None
    return ticket.prepared.session.unmask(ticket.latest.masked_reply)


def textarea(page: str, name: str) -> str:
    """What a browser would put in the textarea called `name`."""
    found = re.search(rf'<textarea name="{name}"[^>]*>(.*?)</textarea>', page, re.DOTALL)
    assert found, f"no textarea {name}"
    return html.unescape(found[1])


BOM = "\ufeff"


def csv_body(portal: Portal) -> str:
    """reviews.csv as Excel gets it: it must open with a UTF-8 BOM. Returned without the BOM."""
    reply = portal.client.get("/reviews.csv")
    assert reply.content.startswith(BOM.encode("utf-8"))
    assert reply.text.startswith(BOM)
    return reply.text.removeprefix(BOM)


def squash(page: str) -> str:
    """The visible text of a page, roughly: no tags, one space between words."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


# ---- security --------------------------------------------------------------------------------


def test_post_requests_need_the_token_and_our_origin(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    client = TestClient(create_app(world.desk, port=8090))
    page = client.get("/")
    assert page.status_code == 200 and "Freshdesk Auto Response" in page.text
    token = re.search(r'name="csrf" value="([^"]+)"', page.text)
    assert token
    week = {"company_id": "77", "week": "2026-10-05"}
    assert client.post("/fetch", data=week).status_code == 403
    foreign = {"origin": "https://evil.example"}
    data = {**week, "csrf": token[1]}
    assert client.post("/fetch", data=data, headers=foreign).status_code == 403
    ok = client.post(
        "/fetch", data=data, headers={"origin": "http://127.0.0.1:8090"}, follow_redirects=False
    )
    assert ok.status_code == 303 and sorted(world.desk.tickets) == [1, 2, 6]
    shown_page = client.get("/?ticket=1").text
    assert (
        "Tharindu Abeywickrama" in shown_page and "&lt;PERSON_1&gt;" in shown_page
    )  # masked toggle


def test_review_posts_need_the_token(portal: Portal) -> None:
    client, text = portal.client, shown(portal.world.desk, 1)
    assert client.post("/tickets/1/approve", data={"text": text}).status_code == 403
    reject = {"reason": "r", "reply": "Hi,\n\nx"}
    assert client.post("/tickets/1/reject", data=reject).status_code == 403
    assert client.post("/tickets/1/retry", data={}).status_code == 403
    foreign = {"origin": "https://evil.example"}
    data = {"csrf": portal.token, "text": text}
    assert client.post("/tickets/1/approve", data=data, headers=foreign).status_code == 403
    assert portal.world.fd.notes == [] and portal.world.desk.tickets[1].state == "ready"


def test_the_old_rate_route_is_gone(portal: Portal) -> None:
    assert portal.post("/tickets/1/rate", rating="usable").status_code == 404


# ---- the draft, edit box and reject form ------------------------------------------------------


def test_ready_ticket_shows_the_draft_in_an_edit_box(portal: Portal) -> None:
    page = portal.page(1)
    assert '<textarea name="text"' in page and "Hi,\n\nPlease note" in html.unescape(page)
    draft = shown(portal.world.desk, 1)  # the box holds the whole draft, not just a greeting
    assert textarea(page, "text") == draft
    assert draft.startswith("Hi,\n\nPlease note") and draft.endswith("\n\nAI Auto Reply Agent")
    assert 'action="/tickets/1/approve"' in page and "Approve and post as private note" in page
    assert 'action="/tickets/1/reject"' in page and 'name="reason"' in page
    assert 'name="reply"' in page and "Why is the draft wrong?" in page
    assert textarea(page, "reply") == "Hi,\n\n"
    assert "Reject and post my reply" in page
    assert page.index('action="/tickets/1/approve"') < page.index('action="/tickets/1/reject"')
    assert "/rate" not in page and "rewrite" not in page.lower()
    assert "Earlier versions" not in page and "Draft again" in page


def test_approve_form_posts_the_edited_text(portal: Portal) -> None:
    edited = shown(portal.world.desk, 1).replace("Leave Entitlement", "Leave Entitlement screen")
    r = portal.post("/tickets/1/approve", text=edited)
    world = portal.world
    assert r.status_code == 303 and r.headers["location"] == "/?ticket=1"
    assert len(world.fd.notes) == 1 and world.fd.notes[0]["private"] is True
    assert "Leave Entitlement screen" in world.fd.notes[0]["body"]
    assert world.desk.tickets[1].rating == "approved_with_edits"
    page = portal.page(1)
    assert "Approved with edits" in page and POSTED in page
    assert "Leave Entitlement screen" in page  # the final text is on the page
    assert '<textarea name="text"' not in page and 'action="/tickets/1/reject"' not in page
    assert "Draft again" not in page and "4001" in page


def test_a_browser_sent_unchanged_draft_is_approved_as_is(portal: Portal) -> None:
    crlf = shown(portal.world.desk, 1).replace("\n", "\r\n") + "\r\n"  # a textarea sends CRLF
    portal.post("/tickets/1/approve", text=crlf)
    assert portal.world.desk.tickets[1].rating == "approved_as_is"
    assert ">Approved as-is</span>" in portal.page(1)


def test_reject_posts_the_reply_and_the_page_shows_the_review(portal: Portal) -> None:
    reason = "Wrong module for Tharindu Abeywickrama"
    r = portal.post("/tickets/1/reject", reason=reason, reply="Hi,\n\nOpen **Payroll > Payslip**.")
    assert r.status_code == 303
    note = portal.world.fd.notes[0]
    assert note["private"] is True and "Payroll &gt; Payslip" in note["body"]
    assert "AI Auto Reply Agent" not in note["body"]  # the reviewer's own reply is not signed
    page = portal.page(1)
    assert ">Rejected</span>" in page and reason in html.unescape(page)  # unmasked while loaded
    assert "Payroll &gt; Payslip" in page and POSTED in page
    assert "Approved" not in page  # a rejected ticket never reads "Approved"
    assert 'action="/tickets/1/reject"' not in page


def test_reject_without_reason_shows_an_error_and_posts_nothing(portal: Portal) -> None:
    r = portal.post("/tickets/1/reject", reason="", reply="Hi,\n\nx", follow=True)
    assert portal.world.fd.notes == [] and "Say why the draft is rejected" in r.text
    assert "reason" in portal.page(1).lower() and portal.world.desk.tickets[1].state == "ready"


def test_reject_with_only_the_greeting_posts_nothing(portal: Portal) -> None:
    prefilled = textarea(portal.page(1), "reply")  # what the browser sends if it is left alone
    r = portal.post("/tickets/1/reject", reason="wrong", reply=prefilled, follow=True)
    assert portal.world.fd.notes == [] and "between the greeting and the signature" in r.text
    assert portal.world.desk.tickets[1].state == "ready"  # the desk rule, through the route


def test_a_blocked_draft_shows_its_reason_above_the_edit_box(
    settings: Settings, masker: PiiMasker
) -> None:
    portal = drafted_portal(settings, masker, "Please call Tharindu Abeywickrama.", GOOD)
    page = portal.page(1)
    assert "Approve blocked" in page and "personal data" in page
    assert page.index("Approve blocked") < page.index('<textarea name="text"')
    draft = textarea(page, "text")
    assert "Tharindu Abeywickrama" in draft  # the reviewer sees the real text to fix it
    r = portal.post("/tickets/1/approve", text=draft, follow=True)
    assert "Edit the draft or reject it" in r.text and portal.world.fd.notes == []


def test_an_unusable_draft_can_only_be_rejected_with_a_written_reply(
    settings: Settings, masker: PiiMasker
) -> None:
    portal = drafted_portal(settings, masker, "Hello,\n", GOOD)  # nothing but a greeting
    page = portal.page(1)
    assert "Approve blocked: no usable draft" in page and "write your reply" in page
    assert 'action="/tickets/1/approve"' not in page and '<textarea name="text"' not in page
    assert "Approve and post as private note" not in page
    assert textarea(page, "reason") == "No usable draft"  # filled in for the reviewer
    assert textarea(page, "reply") == "Hi,\n\n"  # the reply box keeps its greeting
    assert 'action="/tickets/1/reject"' in page and "Reject and post my reply" in page
    typed = "Hi,\n\nPlease open Payslip.\n\nAI Auto Reply Agent"
    r = portal.post("/tickets/1/approve", text=typed, follow=True)  # a hand-made request
    assert "There is no AI draft to approve" in r.text
    desk = portal.world.desk
    assert portal.world.fd.notes == [] and desk.review_entries() == []
    assert desk.tickets[1].state == "ready" and desk.tickets[1].rating is None
    r = portal.post("/tickets/1/reject", reason="No usable draft", reply=typed, follow=True)
    assert r.status_code == 200 and len(portal.world.fd.notes) == 1
    assert desk.tickets[1].rating == "rejected" and desk.tickets[1].state == "posted"
    assert [e["rating"] for e in desk.review_entries()] == ["rejected"]


def test_a_usable_draft_starts_with_an_empty_reason(portal: Portal) -> None:
    page = portal.page(1)
    assert textarea(page, "reason") == "" and "No usable draft" not in page
    assert 'action="/tickets/1/approve"' in page


@pytest.mark.parametrize(
    ("state", "button"),
    [
        ("fetched", "Draft this ticket"),
        ("ready", "Draft again"),
        ("failed", "Draft again"),
        ("stale", "Draft again"),
        ("posted", None),
        ("reviewed_demo", None),
        ("posting", None),
        ("post_failed", None),
    ],
)
def test_the_draft_button_by_state(portal: Portal, state: State, button: str | None) -> None:
    portal.world.desk.tickets[2].state = state
    page = portal.page(2)
    action = 'action="/tickets/2/draft"'
    assert (action in page) is (button is not None)
    if button:
        assert button in page


def test_text_from_tickets_and_reviewers_is_escaped(settings: Settings, masker: PiiMasker) -> None:
    portal = drafted_portal(settings, masker, "</textarea><script>alert(1)</script> Done.", GOOD)
    page = portal.page(1)
    assert "<script>alert(1)</script>" not in page
    assert "</textarea><script>" in textarea(page, "text")  # it survived as text, in the box
    portal.world.replies.append(GOOD)
    portal.post("/demo", subject="<script>alert(2)</script>", description="Help <b>me</b>.")
    demo = portal.page(-1)
    assert "<script>alert(2)</script>" not in demo and "&lt;script&gt;alert(2)" in demo
    # what a reviewer types is escaped too (the masker already strips tags from stored text)
    portal.post("/tickets/2/reject", reason='5 > 3 & "x"', reply="Hi,\n\nUse A > B & C.")
    done = portal.page(2)
    assert "5 &gt; 3 &amp; &#34;x&#34;" in done and "<p>Hi,</p><p>Use A &gt; B &amp; C.</p>" in done
    assert "5 > 3" not in done and "A > B" not in done


# ---- retry after a failed post ---------------------------------------------------------------


def test_failed_post_offers_retry_and_retry_posts_once(portal: Portal) -> None:
    world, edited = portal.world, shown(portal.world.desk, 1) + "\n\nOne more thing."
    world.fd.fail_notes = True
    r = portal.post("/tickets/1/approve", text=edited, follow=True)
    assert world.fd.notes == [] and "Post failed" in r.text
    page = portal.page(1)
    assert 'action="/tickets/1/retry"' in page and "Retry posting" in page
    assert (
        "Review again" not in page and "One more thing." in page and "Approved with edits" in page
    )
    assert '<textarea name="text"' not in page  # a failed post is retried, not reviewed again
    world.fd.fail_notes = False
    assert portal.post("/tickets/1/retry").status_code == 303
    assert len(world.fd.notes) == 1 and "One more thing." in world.fd.notes[0]["body"]
    page = portal.page(1)
    assert POSTED in page and "Retry posting" not in page
    portal.post("/tickets/1/retry")  # a second click posts nothing
    assert len(world.fd.notes) == 1


def test_failed_post_after_a_restart_offers_review_again(
    settings: Settings, masker: PiiMasker
) -> None:
    first = drafted_portal(settings, masker)
    first.world.fd.fail_notes = True
    first.post("/tickets/1/approve", text=shown(first.world.desk, 1))
    again = open_portal(World(settings, masker))  # the text of the review is gone
    assert again.world.desk.tickets[1].state == "post_failed"
    page = again.page(1)
    assert "Review again" in page and "Retry posting" not in page
    again.world.desk.fetch(77, date(2026, 10, 5))  # so that the draft can be reviewed again
    r = again.post("/tickets/1/retry", follow=True)
    assert "Check the ticket in Freshdesk" in r.text and again.world.fd.notes == []
    page = again.page(1)
    assert again.world.desk.tickets[1].state == "ready" and '<textarea name="text"' in page
    assert "Review again" not in page


def test_a_reviewed_ticket_after_a_restart_shows_masked_text(
    settings: Settings, masker: PiiMasker
) -> None:
    first = drafted_portal(settings, masker)
    first.post(
        "/tickets/1/reject",
        reason="Wrong module for Tharindu Abeywickrama",
        reply="Hi,\n\nTharindu Abeywickrama, use **Payslip**.",
    )
    page = open_portal(World(settings, masker)).page(1)  # not fetched again: no mask session
    assert "Tharindu" not in page and "Abeywickrama" not in page
    assert "Wrong module for &lt;PERSON_1&gt;" in page and "&lt;PERSON_1&gt;, use" in page
    assert ">Rejected</span>" in page and POSTED in page


def test_a_ticket_carried_over_from_the_demo_version_renders(
    settings: Settings, masker: PiiMasker
) -> None:
    settings.reply_data_dir.mkdir(parents=True)
    old = {
        "id": 1,
        "company_id": 77,
        "subject_masked": "Leave balance wrong for <PERSON_1> (1)",
        "status_name": "Open",
        "created_at": "2026-10-05T03:00:00+00:00",
        "state": "posted",
        "note_id": 4001,
        "posted_version": 2,
        "source_hash": "abc",
        "drafts": [],
    }
    state = {"company_id": 77, "week": "2026-10-05", "tickets": [old]}
    (settings.reply_data_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    page = open_portal(World(settings, masker)).page(1)
    assert POSTED in page and "4001" in page and "earlier version" in page
    assert "Retry posting" not in page and '<textarea name="text"' not in page


# ---- accuracy and the csv ----------------------------------------------------------------------


def test_accuracy_line_and_csv(portal: Portal) -> None:
    desk = portal.world.desk
    portal.post("/tickets/1/approve", text=shown(desk, 1))
    portal.post(
        "/tickets/2/reject", reason="Wrong module for Tharindu Abeywickrama", reply="Hi,\n\nx"
    )
    page = portal.page()
    assert "2 reviewed" in page and "50%" in page
    assert "Pilot: 2 reviewed · as-is 50% · with edits 0% · rejected 50%" in squash(page)
    assert "Demo: 0 reviewed" in squash(page) and 'href="/reviews.csv"' in page
    reply = portal.client.get("/reviews.csv")
    assert reply.headers["content-type"].startswith("text/csv")
    csv_text = csv_body(portal)
    header = "at,ticket_id,demo,rating,draft_version,kind,confidence,reason_masked,note_id,cost_usd"
    assert csv_text.splitlines()[0] == header
    assert tuple(header.split(",")) == REVIEW_COLUMNS == tuple(desk.review_entries()[0])
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert [r[3] for r in rows[1:]] == ["approved_as_is", "rejected"]
    assert [r[1] for r in rows[1:]] == ["1", "2"] and rows[2][8] == "4002"
    assert "Tharindu" not in csv_text and "<PERSON_1>" in csv_text


def test_accuracy_line_before_any_review(portal: Portal) -> None:
    text = squash(portal.page())
    dash = "\N{EN DASH}"  # shown when there is nothing to divide by
    assert f"Pilot: 0 reviewed · as-is {dash} · with edits {dash} · rejected {dash}" in text
    assert "Demo: 0 reviewed" in text
    csv_text = csv_body(portal)  # the header alone
    assert csv_text.count("\n") == 1 and csv_text.startswith("at,ticket_id,")


@pytest.mark.parametrize(
    ("count", "total", "expected"),
    [
        (0, 0, "\N{EN DASH}"),
        (0, 5, "0%"),
        (1, 3, "33%"),
        (2, 3, "67%"),
        (1, 8, "13%"),
        (5, 5, "100%"),
    ],
)
def test_percent_rounds_half_up(count: int, total: int, expected: str) -> None:
    assert percent(count, total) == expected


def test_csv_cells_cannot_start_a_formula(portal: Portal) -> None:
    portal.post("/tickets/1/reject", reason="=1+1 is wrong", reply="Hi,\n\nx")
    rows = list(csv.reader(io.StringIO(csv_body(portal))))
    assert rows[1][7] == "'=1+1 is wrong"
    assert rows[1][0].startswith("20")  # other cells are untouched


@pytest.mark.parametrize("cell", ["=1+1", "+1", "-1", "@a", "\tx", "\rx"])
def test_safe_cell_defuses_a_formula(cell: str) -> None:
    assert safe_cell(cell) == "'" + cell


@pytest.mark.parametrize("cell", ["abc", "", "2026-10-13T05:00:00+00:00", None, 5, -1.5, True])
def test_safe_cell_leaves_other_cells_alone(cell: object) -> None:
    assert safe_cell(cell) == cell


# ---- demo tickets ----------------------------------------------------------------------------


def test_the_demo_form_posts_with_attachments(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    client = TestClient(create_app(world.desk, port=8090))
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/").text)
    assert token
    response = client.post(
        "/demo",
        data={
            "csrf": token[1],
            "subject": "Payslip",
            "description": "Payslip is blank. Thanks, Nadeesha Kumarage",
            "requester_name": "Nadeesha Kumarage",
        },
        files=[("files", ("error.png", b"\x89PNG", "image/png"))],
        follow_redirects=False,
    )
    assert response.status_code == 303 and response.headers["location"] == "/?ticket=-1"
    page = client.get("/?ticket=-1").text
    assert "error.png" in page and "Approve (demo, not posted)" in page


def test_demo_ticket_review_on_the_page(portal: Portal) -> None:
    world = portal.world
    world.replies.append(GOOD)
    portal.post("/demo", subject="Leave", description="My leave balance is wrong.")
    page = portal.page(-1)
    assert "Approve (demo, not posted)" in page and "Reject (demo, not posted)" in page
    assert textarea(page, "text").startswith("Hi,\n\n")
    before = len(world.fd.requests)
    r = portal.post("/tickets/-1/approve", text=textarea(page, "text") + "\nOne more thing.")
    assert r.status_code == 303 and len(world.fd.requests) == before  # no Freshdesk request
    page = portal.page(-1)
    assert DEMO_DONE in page and "Approved with edits" in page and "One more thing." in page
    assert "Demo: 1 reviewed" in squash(page) and "Pilot: 0 reviewed" in squash(page)
    world.replies.append(GOOD)
    portal.post("/demo", subject="Payslip", description="Payslip is blank.")
    portal.post("/tickets/-2/reject", reason="not covered", reply="Hi,\n\nWe will check.")
    page = portal.page(-2)
    assert DEMO_DONE in page and ">Rejected</span>" in page and "not covered" in page
    assert "Demo: 2 reviewed" in squash(page)
    assert world.fd.notes == [] and len(world.fd.requests) == before


# ---- the page while a job runs -----------------------------------------------------------------


def test_the_page_reload_while_busy_leaves_typed_text_alone(portal: Portal) -> None:
    assert "setInterval" not in portal.page(1)  # nothing runs: no reload at all
    portal.world.desk._busy = "Drafting"
    page = portal.page(1)
    assert "location.reload" in page and "el.value !== el.defaultValue" in page
    assert '<noscript><meta http-equiv="refresh"' in page  # without scripts: reload as before
    assert "Drafting… (the page refreshes by itself)" in page


# ---- every state renders -----------------------------------------------------------------------


def test_the_page_renders_in_every_state(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    client = TestClient(create_app(world.desk, port=8090))
    ticket_id = world.desk.add_demo("Leave", "My leave balance is wrong.")
    ticket = world.desk.tickets[ticket_id]
    for state in get_args(State.__value__):
        ticket.state = state
        page = client.get(f"/?ticket={ticket_id}")
        assert page.status_code == 200 and "Leave" in page.text


def test_a_reviewed_ticket_renders_in_every_state(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    client = TestClient(create_app(world.desk, port=8090))
    ticket_id = world.desk.add_demo("Leave", "My leave balance is wrong.")
    world.desk.reject(ticket_id, "not covered", "Hi,\n\nWe will check.")
    ticket = world.desk.tickets[ticket_id]
    assert ticket.rating == "rejected" and ticket.final_masked and ticket.reason_masked
    for state in get_args(State.__value__):
        ticket.state = state
        ticket.pending_text = "Hi,\n\nWe will check." if state == "post_failed" else None
        page = client.get(f"/?ticket={ticket_id}")
        assert page.status_code == 200
        if state in ("posted", "reviewed_demo", "posting", "post_failed"):
            assert "We will check." in page.text and "not covered" in page.text
    ticket.prepared = None  # as after a restart
    for state in get_args(State.__value__):
        ticket.state = state
        assert client.get(f"/?ticket={ticket_id}").status_code == 200
