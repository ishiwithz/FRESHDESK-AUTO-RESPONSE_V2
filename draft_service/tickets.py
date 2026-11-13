"""Which tickets the operator page shows, and what it shows of each (decisions 4 and 5).

A ticket is waiting when it is Open or Pending and no human agent has replied. Freshdesk's
automated acknowledgement is an e-mail notification, not a reply: it does not set the ticket's
response times and is not a conversation, so it does not count.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from draft_service.freshdesk import FreshdeskClient, FreshdeskError, parse_time

log = logging.getLogger(__name__)

OPEN = 2
PENDING = 3
STATUS_NAMES = {OPEN: "Open", PENDING: "Pending"}
AI_SIGN_OFF = "AI Assistant"  # last line of our private note; also how we recognise it

_LIST_INCLUDE = "stats,requester,company"
_TICKET_INCLUDE = "stats,requester,company"

Conversation = Mapping[str, Any]


@dataclass(frozen=True)
class TicketView:
    """What the page shows of a ticket. `description` is empty in the list (Freshdesk omits it)."""

    id: int
    subject: str
    description: str
    client_name: str
    client_email: str
    client_phone: str
    company_id: int | None
    company_name: str
    status: int
    created_at: datetime

    @property
    def status_name(self) -> str:
        return STATUS_NAMES.get(self.status, str(self.status))


def _text(value: object) -> str:
    return str(value).strip() if value is not None else ""


def to_view(ticket: Mapping[str, Any]) -> TicketView:
    requester = ticket.get("requester") or {}
    company = ticket.get("company") or {}
    company_id = ticket.get("company_id") or company.get("id")
    return TicketView(
        id=int(ticket["id"]),
        subject=_text(ticket.get("subject")),
        description=_text(ticket.get("description_text")),
        client_name=_text(requester.get("name")),
        client_email=_text(requester.get("email")),
        client_phone=_text(requester.get("phone") or requester.get("mobile")),
        company_id=int(company_id) if company_id else None,
        company_name=_text(company.get("name")),
        status=int(ticket.get("status") or 0),
        created_at=parse_time(str(ticket["created_at"])),
    )


def is_waiting(ticket: Mapping[str, Any]) -> bool:
    """Open or Pending, and no agent has responded according to the ticket's stats."""
    if ticket.get("status") not in (OPEN, PENDING):
        return False
    stats = ticket.get("stats") or {}
    return not stats.get("first_responded_at") and not stats.get("agent_responded_at")


def _with_names(client: FreshdeskClient, tickets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Requester and company filled in by ID, for a Freshdesk that lists tickets with stats only."""
    contacts: dict[int, dict[str, Any]] = {}
    companies: dict[int, dict[str, Any]] = {}
    filled = []
    for ticket in tickets:
        requester_id, company_id = ticket.get("requester_id"), ticket.get("company_id")
        if requester_id and requester_id not in contacts:
            contacts[requester_id] = client.contact(requester_id)
        if company_id and company_id not in companies:
            companies[company_id] = client.company(company_id)
        filled.append(
            {
                **ticket,
                "requester": contacts.get(requester_id) if requester_id else None,
                "company": companies.get(company_id) if company_id else None,
            }
        )
    return filled


def load_waiting(client: FreshdeskClient, since: datetime) -> list[TicketView]:
    """The waiting tickets updated since `since`, newest first."""
    try:
        waiting = [t for t in client.tickets_updated_since(since, _LIST_INCLUDE) if is_waiting(t)]
    except FreshdeskError as exc:
        if exc.status_code != 400:
            raise
        log.warning("ticket list refused the combined include; reading names one by one")
        tickets = client.tickets_updated_since(since, "stats")
        waiting = _with_names(client, [t for t in tickets if is_waiting(t)])
    views = sorted((to_view(t) for t in waiting), key=lambda v: v.created_at, reverse=True)
    log.info("waiting tickets loaded", extra={"tickets": len(views)})
    return views


def load_ticket(client: FreshdeskClient, ticket_id: int) -> TicketView:
    """One ticket with its description, requester and company."""
    return to_view(client.ticket(ticket_id, _TICKET_INCLUDE))


def has_agent_reply(conversations: Iterable[Conversation]) -> bool:
    """A public message that did not come from the client: a human agent replied."""
    return any(not c.get("private") and not c.get("incoming") for c in conversations)


def has_ai_note(conversations: Iterable[Conversation]) -> bool:
    """Our own private note is already on the ticket (it ends with the sign-off)."""
    return any(
        c.get("private") and _text(c.get("body_text")).endswith(AI_SIGN_OFF) for c in conversations
    )


def client_messages(conversations: Iterable[Conversation]) -> list[str]:
    """The client's public follow-up messages, oldest first. Private notes never (hard rule 3)."""
    public = [c for c in conversations if not c.get("private") and c.get("incoming")]
    public.sort(key=lambda c: str(c.get("created_at") or ""))
    return [text for c in public if (text := _text(c.get("body_text")))]
