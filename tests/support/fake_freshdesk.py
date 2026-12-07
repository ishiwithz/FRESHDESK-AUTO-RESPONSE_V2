"""A Freshdesk made of synthetic tickets, served through `httpx.MockTransport`."""

from __future__ import annotations

import json
from typing import Any

import httpx

from draft_service.freshdesk import FreshdeskClient
from kb_core.config import Settings


def ticket(
    ticket_id: int,
    *,
    status: int = 2,
    responded: bool = False,
    company: tuple[int, str] | None = (501, "Acme Lanka (Pvt) Ltd"),
    requester: str = "Nimal Perera",
    subject: str = "Cannot apply annual leave",
    description: str = "Nimal Perera cannot apply leave. Call 077 123 4567.",
    created_at: str = "2026-11-10T04:00:00Z",
) -> dict[str, Any]:
    stamp = "2026-11-10T06:00:00Z" if responded else None
    return {
        "id": ticket_id,
        "subject": subject,
        "description_text": description,
        "status": status,
        "created_at": created_at,
        "requester_id": 9000 + ticket_id,
        "company_id": company[0] if company else None,
        "requester": {
            "id": 9000 + ticket_id,
            "name": requester,
            "email": "nimal.perera@acme-lanka.example",
            "phone": "0771234567",
        },
        "company": {"id": company[0], "name": company[1]} if company else None,
        "stats": {"first_responded_at": stamp, "agent_responded_at": stamp},
    }


class FakeFreshdesk:
    """Holds tickets and conversations; records every request and every posted note."""

    def __init__(self, tickets: list[dict[str, Any]] | None = None) -> None:
        self.tickets = {t["id"]: t for t in tickets or []}
        self.conversations: dict[int, list[dict[str, Any]]] = {}
        self.agents = [
            {"id": 1, "contact": {"name": "Kasun Fernando", "email": "kasun@support.example"}},
            {"id": 77, "contact": {"name": "Auto Responder", "email": "Auto@support.example"}},
        ]
        self.requests: list[httpx.Request] = []
        self.notes: list[tuple[int, dict[str, Any]]] = []
        self.refuse_combined_include = False
        self.fail_notes = False
        self.fail_list = False

    def client(self) -> FreshdeskClient:
        settings = Settings(  # type: ignore[call-arg]
            _env_file=None,
            database_url="postgresql://x",
            freshdesk_domain="example.freshdesk.test",
            freshdesk_api_key="fd-key",
        )
        return FreshdeskClient(settings, httpx.MockTransport(self._handle), pace=False)

    def acknowledge(self, *ticket_ids: int, agent_id: int = 77) -> None:
        """The automated acknowledgement (a public reply by the automation agent) on each ticket,
        after the due-date note (a private system note)."""
        for ticket_id in ticket_ids:
            self.conversations.setdefault(ticket_id, []).extend(
                [
                    {
                        "private": True,
                        "incoming": False,
                        "user_id": None,
                        "source": 15,
                        "body_text": "Due date set.",
                        "created_at": "2026-11-13T05:00:00Z",
                    },
                    {
                        "private": False,
                        "incoming": False,
                        "user_id": agent_id,
                        "source": 0,
                        "body_text": "We received your request.",
                        "created_at": "2026-11-13T05:00:01Z",
                    },
                ]
            )

    def writes(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method != "GET"]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        parts = request.url.path.removeprefix("/api/v2/").split("/")
        if request.method == "POST":
            return self._post(parts, request)
        if request.method != "GET":
            return httpx.Response(405)
        page = int(request.url.params.get("page", "1"))
        if parts == ["tickets"]:
            if self.fail_list:
                return httpx.Response(401)
            if self.refuse_combined_include and "," in request.url.params.get("include", ""):
                return httpx.Response(400, json={"description": "Validation failed"})
            tickets = list(self.tickets.values())
            if company := request.url.params.get("company_id"):
                tickets = [t for t in tickets if str(t["company_id"]) == company]
            listed = [self._listed(t, request) for t in tickets]
            return httpx.Response(200, json=listed if page == 1 else [])
        if parts == ["companies", "autocomplete"]:
            # Freshdesk matches the start of the name; the client keeps the exact match only
            name = request.url.params.get("name", "").casefold()
            companies = {
                t["company"]["id"]: t["company"]
                for t in self.tickets.values()
                if t["company"] and t["company"]["name"].casefold().startswith(name)
            }
            return httpx.Response(200, json={"companies": list(companies.values())})
        if parts == ["agents"]:
            return httpx.Response(200, json=self.agents if page == 1 else [])
        if parts[0] == "tickets" and len(parts) == 2:
            found = self.tickets.get(int(parts[1]))
            return httpx.Response(200, json=found) if found else httpx.Response(404)
        if parts[0] == "tickets" and parts[2:] == ["conversations"]:
            items = self.conversations.get(int(parts[1]), [])
            return httpx.Response(200, json=items if page == 1 else [])
        if parts[0] in ("contacts", "companies") and len(parts) == 2:
            key = "requester" if parts[0] == "contacts" else "company"
            for item in self.tickets.values():
                if item[key] and item[key]["id"] == int(parts[1]):
                    return httpx.Response(200, json=item[key])
        return httpx.Response(404)

    @staticmethod
    def _listed(item: dict[str, Any], request: httpx.Request) -> dict[str, Any]:
        included = request.url.params.get("include", "").split(",")
        listed = {k: v for k, v in item.items() if k != "description_text"}
        for key in ("requester", "company"):
            if key not in included:
                listed.pop(key)
        return listed

    def _post(self, parts: list[str], request: httpx.Request) -> httpx.Response:
        if parts[0] == "tickets" and parts[2:] == ["notes"]:
            if self.fail_notes:
                return httpx.Response(500)
            body = json.loads(request.content)
            self.notes.append((int(parts[1]), body))
            return httpx.Response(201, json={"id": 7000 + len(self.notes)})
        return httpx.Response(405)
