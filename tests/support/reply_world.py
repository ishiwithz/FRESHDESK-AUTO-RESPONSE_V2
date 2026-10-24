"""Shared fakes for the reply assistant tests: a fake Freshdesk (httpx.MockTransport), a FakeAI,
the real masker and a Desk wired to them. All data is synthetic."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

import httpx

from kb_core.config import Settings
from kb_core.masking import MaskSession, PiiMasker
from kb_core.search import Hit
from reply_assistant.desk import Desk
from reply_assistant.freshdesk import FreshdeskClient
from tests.support.fake_ai import FakeAI

COMPANY = {"id": 77, "name": "Freshdesk Auto Response"}
OTHER = {"id": 78, "name": "Freshdesk Auto Response Old"}
REQUESTER = {"id": 501, "name": "Tharindu Abeywickrama", "email": "tharindu@example.com"}
AGENT = {"id": 9001, "contact": {"name": "Dilshan Gunawardhana", "email": "dg@example.org"}}
CHUNK = uuid.UUID("00000000-0000-0000-0000-000000000001")

# What the model returns: the body of the reply only. The system adds the greeting and signature.
GOOD = "Please note that the balance comes from **Leave Entitlement**."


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


def make_settings(tmp: Path, companies: tuple[str, ...] = (COMPANY["name"],)) -> Settings:
    """Settings for the tests; `companies` are the REPLY_COMPANIES (COMPANY by default, add OTHER
    for a test that switches company)."""
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://x",
        freshdesk_domain="demo.freshdesk.com",
        freshdesk_api_key="k",
        reply_companies=list(companies),
        reply_data_dir=tmp / "reply",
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
