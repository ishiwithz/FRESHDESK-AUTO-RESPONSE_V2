"""Reply assistant: fake Freshdesk (httpx.MockTransport), FakeAI, the real masker. All data is
synthetic."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from kb_core.config import Settings
from kb_core.masking import MaskedText, MaskSession, PiiMasker
from kb_core.search import Hit
from reply_assistant.desk import Desk, DeskError
from reply_assistant.freshdesk import FreshdeskClient
from reply_assistant.markdown import to_html
from reply_assistant.tickets import last_monday, week_window
from reply_assistant.web import create_app
from tests.support.fake_ai import FakeAI

COMPANY = {"id": 77, "name": "Freshdesk Auto Response"}
OTHER = {"id": 78, "name": "Freshdesk Auto Response Old"}
REQUESTER = {"id": 501, "name": "Tharindu Abeywickrama", "email": "tharindu@example.com"}
AGENT = {"id": 9001, "contact": {"name": "Dilshan Gunawardhana", "email": "dg@example.org"}}
CHUNK = uuid.UUID("00000000-0000-0000-0000-000000000001")


def ticket(tid: int, created: str, status: int = 2, company: int = 77, **kw: Any) -> dict[str, Any]:
    return {
        "id": tid,
        "subject": f"Leave balance wrong for Tharindu Abeywickrama ({tid})",
        "status": status,
        "company_id": company,
        "requester_id": 501,
        "created_at": created,
        "description_text": "Hi team, my leave balance is wrong. Thanks, Tharindu Abeywickrama",
        "attachments": [],
        **kw,
    }


TICKETS = [
    ticket(1, "2026-10-05T03:00:00Z"),  # in the week, Open
    ticket(2, "2026-10-07T03:00:00Z", status=3),  # Pending
    ticket(3, "2026-10-08T03:00:00Z", status=4),  # Resolved: skipped
    ticket(4, "2026-10-12T03:00:00Z"),  # next week: skipped
    ticket(5, "2026-10-06T03:00:00Z", company=78),  # other company: skipped
    ticket(6, "2026-10-09T03:00:00Z"),  # waiting on client
]
CONVERSATIONS: dict[int, list[dict[str, Any]]] = {
    6: [
        {
            "body_text": "Please share the employee number.",
            "incoming": False,
            "private": False,
            "user_id": 9001,
            "created_at": "2026-10-09T05:00:00Z",
        }
    ],
    1: [
        {
            "body_text": "Internal: client Tharindu Abeywickrama is VIP",
            "incoming": False,
            "private": True,
            "user_id": 9001,
            "created_at": "2026-10-05T05:00:00Z",
        }
    ],
}


class FakeFreshdesk:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.notes: list[dict[str, Any]] = []
        self.fail_notes = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/api/v2")
        if request.method == "POST":
            match = re.fullmatch(r"/tickets/(\d+)/notes", path)
            assert match, path
            if self.fail_notes:
                return httpx.Response(500, json={})
            self.notes.append({"ticket": int(match[1]), **json.loads(request.content)})
            return httpx.Response(201, json={"id": 4000 + len(self.notes)})
        assert request.method == "GET"
        if path == "/companies/autocomplete":
            return httpx.Response(200, json={"companies": [COMPANY, OTHER]})
        if path == "/tickets":
            cid = int(request.url.params["company_id"])
            return httpx.Response(200, json=[t for t in TICKETS if t["company_id"] == cid])
        if m := re.fullmatch(r"/tickets/(\d+)", path):
            return httpx.Response(200, json=next(t for t in TICKETS if t["id"] == int(m[1])))
        if m := re.fullmatch(r"/tickets/(\d+)/conversations", path):
            return httpx.Response(200, json=CONVERSATIONS.get(int(m[1]), []))
        if path == "/contacts/501":
            return httpx.Response(200, json=REQUESTER)
        if path == "/contacts":
            return httpx.Response(200, json=[REQUESTER, {"id": 502, "name": "Ruwani Senarath"}])
        if path == "/agents":
            return httpx.Response(200, json=[AGENT])
        return httpx.Response(404, json={})


def hit() -> Hit:
    return Hit(
        chunk_id=CHUNK,
        document_id=CHUNK,
        source_id="HBS-HRM-ABS",
        title="Absence",
        heading_path="Leave > Leave Entitlement",
        chunk_type="section",
        content="Go to Leave > Leave Entitlement to see the entitlement.",
        score=1.0,
        images=(),
        closed_at=None,
        company_id=None,
    )


def answer(reply: str, sections: list[str] | None = None, kind: str = "how_to") -> str:
    return json.dumps(
        {
            "kind": kind,
            "confidence": "high",
            "reply": reply,
            "guide_sections_used": [str(CHUNK)] if sections is None else sections,
            "asked_client_for": [],
            "notes_for_engineer": "Check the scheme.",
        }
    )


GOOD = "Hi <PERSON_1>,\n\nPlease note that the balance comes from **Leave Entitlement**."


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://x",
        freshdesk_domain="demo.freshdesk.com",
        freshdesk_api_key="k",
        reply_companies=["Freshdesk Auto Response"],
        reply_data_dir=tmp_path / "reply",
        draft_price_input_per_mtok=2.0,
        draft_price_output_per_mtok=8.0,
    )


class World:
    def __init__(self, settings: Settings, masker: PiiMasker, reply: str = GOOD) -> None:
        self.fd = FakeFreshdesk()
        self.replies = [reply]
        self.ai = FakeAI(draft_result=lambda _text: answer(self.replies.pop(0)))
        self.queries: list[str] = []

        def searcher(text: str, company_id: int, session: MaskSession) -> list[Hit]:
            self.queries.append(session.mask(text).text)
            return [hit()]

        self.desk = Desk(
            settings,
            freshdesk=lambda: FreshdeskClient(
                settings, transport=httpx.MockTransport(self.fd), pace=False
            ),
            ai=lambda: self.ai,
            masker=lambda: masker,
            searcher=searcher,
            background=False,
        )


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


def test_flow_masks_drafts_rejects_and_posts_once(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.replies += [GOOD, "Hi <PERSON_1>,\n\nYou are advised to check **Leave Entitlement**."]
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_all()
    assert world.desk.tickets[1].state == "ready" and world.desk.tickets[6].latest is None
    world.desk.reject(1, "Mention Tharindu Abeywickrama's employee number")
    sent = [t.text for t, _ in world.ai.draft_inputs] + world.queries
    for text in sent:
        assert "Tharindu" not in text and "Abeywickrama" not in text
        assert "tharindu@example.com" not in text and "VIP" not in text
    first = world.desk.tickets[1]
    assert [d.version for d in first.drafts] == [1, 2]
    note_id = world.desk.approve(1)
    assert world.desk.approve(1) == note_id  # a second click never posts twice
    assert len(world.fd.notes) == 1
    note = world.fd.notes[0]
    assert note["private"] is True and note["ticket"] == 1
    assert "Hi Tharindu Abeywickrama," in note["body"] and "AI draft" in note["body"]
    audit = world.desk.audit_entries()
    assert [a["result"] for a in audit] == ["posted"] and audit[0]["note_id"] == note_id
    stored = (settings.reply_data_dir / "state.json").read_text(encoding="utf-8")
    stored += settings.reply_data_dir.joinpath("audit.jsonl").read_text(encoding="utf-8")
    assert "Tharindu" not in stored and "example.com" not in stored


def test_a_draft_echoing_ticket_data_is_blocked(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker, reply="Hi Tharindu Abeywickrama,\n\nPlease note ...")
    world.replies.append(GOOD)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    draft = world.desk.tickets[1].latest
    assert draft is not None and draft.blocked and draft.confidence == "low"
    with pytest.raises(DeskError):
        world.desk.approve(1)
    assert world.fd.notes == []


def test_an_invented_placeholder_is_blocked(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker, reply="Hi <PERSON_9>,\n\nPlease note ...")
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


def test_three_rejections_mean_write_manually(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.replies += [GOOD, GOOD]
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    for _ in range(3):
        world.desk.reject(1, "shorter please")
    assert world.desk.tickets[1].state == "write_manually"
    assert len(world.desk.tickets[1].drafts) == 3


def test_a_failed_post_is_audited_and_can_be_retried(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    world.fd.fail_notes = True
    with pytest.raises(DeskError):
        world.desk.approve(1)
    assert world.desk.tickets[1].state == "post_failed"
    world.fd.fail_notes = False
    world.desk.approve(1)
    assert [a["result"] for a in world.desk.audit_entries()] == ["failed", "posted"]


def test_drafts_survive_a_restart_and_fetch(settings: Settings, masker: PiiMasker) -> None:
    world = World(settings, masker)
    world.desk.fetch(77, date(2026, 10, 5))
    world.desk.draft_one(1)
    again = World(settings, masker)
    restored = again.desk.tickets[1]
    assert restored.latest is not None and restored.prepared is None
    again.desk.fetch(77, date(2026, 10, 5))
    assert again.desk.tickets[1].state == "ready" and again.desk.tickets[1].prepared


def test_markdown_is_escaped() -> None:
    html = to_html("Hi <b>x</b>,\n\n1. Go to **Leave**\n2. Save\n\n- a")
    assert "&lt;b&gt;" in html and "<strong>Leave</strong>" in html
    assert "<ol><li>" in html and "<ul><li>a</li></ul>" in html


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
    shown = client.get("/?ticket=1").text
    assert "Tharindu Abeywickrama" in shown and "&lt;PERSON_1&gt;" in shown  # masked toggle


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
    assert world.desk.approve(ticket_id) is None
    assert ticket.state == "approved_demo" and world.fd.requests == []
    stored = (settings.reply_data_dir / "state.json").read_text(encoding="utf-8")
    assert "Tharindu" not in stored and str(ticket_id) not in stored


def test_a_demo_ticket_needs_a_description(settings: Settings, masker: PiiMasker) -> None:
    with pytest.raises(DeskError):
        World(settings, masker).desk.add_demo("Title only", "  ")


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
