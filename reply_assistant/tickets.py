"""Tickets of one company and week, read from Freshdesk into plain views (no masking here)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from kb_core.masking.known import KnownValues
from reply_assistant.freshdesk import Company, FreshdeskClient, parse_time

OPEN, PENDING = 2, 3
STATUS_NAMES = {2: "Open", 3: "Pending", 4: "Resolved", 5: "Closed"}

type Author = Literal["client", "agent"]


@dataclass(frozen=True)
class Message:
    author: Author
    name: str
    body: str
    at: datetime
    attachments: int = 0


@dataclass(frozen=True)
class TicketView:
    id: int
    company_id: int
    subject: str
    status: int
    created_at: datetime
    requester_name: str
    messages: tuple[Message, ...]
    known: KnownValues = field(repr=False)
    attachment_names: tuple[str, ...] = ()  # demo tickets only; listed, never read

    @property
    def status_name(self) -> str:
        return STATUS_NAMES.get(self.status, str(self.status))

    @property
    def attachments(self) -> int:
        return sum(m.attachments for m in self.messages)

    @property
    def waiting_on_client(self) -> bool:
        """The last public message is ours: nothing to draft (spec section 4.1)."""
        return bool(self.messages) and self.messages[-1].author == "agent"


def last_monday(today: date) -> date:
    """The Monday of the week before the one `today` is in."""
    return today - timedelta(days=today.weekday() + 7)


def week_window(monday: date, tz: str) -> tuple[datetime, datetime]:
    """Monday 00:00 to the next Monday 00:00 in `tz`, as UTC."""
    zone = ZoneInfo(tz)
    start = datetime.combine(monday, time(0), zone)
    end = datetime.combine(monday + timedelta(days=7), time(0), zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def in_week(ticket: dict[str, Any], start: datetime, end: datetime) -> bool:
    created = parse_time(str(ticket["created_at"]))
    return start <= created < end and ticket.get("status") in (OPEN, PENDING)


def _name(person: dict[str, Any] | None) -> str:
    if not person:
        return ""
    contact = person.get("contact")
    if isinstance(contact, dict):
        return str(contact.get("name") or "")
    return str(person.get("name") or "")


def _strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(v).strip() for v in values if v and str(v).strip()))


class Directory:
    """Agents and company contacts, fetched once per run."""

    def __init__(self, client: FreshdeskClient) -> None:
        self._client = client
        self._agents: dict[int, str] | None = None
        self._contacts: dict[int, list[dict[str, Any]]] = {}

    def agents(self) -> dict[int, str]:
        if self._agents is None:
            self._agents = {int(a["id"]): _name(a) for a in self._client.agents()}
        return self._agents

    def contacts(self, company_id: int) -> list[dict[str, Any]]:
        if company_id not in self._contacts:
            self._contacts[company_id] = self._client.company_contacts(company_id)
        return self._contacts[company_id]


def _message(
    conv: dict[str, Any], requester_id: int, agents: dict[int, str], requester: str
) -> Message:
    user_id = int(conv.get("user_id") or 0)
    agent = not conv.get("incoming") and user_id != requester_id
    name = agents.get(user_id, "Support") if agent else requester
    return Message(
        author="agent" if agent else "client",
        name=name,
        body=str(conv.get("body_text") or ""),
        at=parse_time(str(conv["created_at"])),
        attachments=len(conv.get("attachments") or []),
    )


def load_ticket(
    client: FreshdeskClient, directory: Directory, ticket_id: int, company: Company
) -> TicketView:
    """The ticket with its public conversation, oldest first; private notes are dropped."""
    raw = client.ticket(ticket_id)
    requester_id = int(raw.get("requester_id") or 0)
    requester = client.contact(requester_id) if requester_id else {}
    requester_name = _name(requester)
    agents = directory.agents()
    first = Message(
        author="client",
        name=requester_name,
        body=str(raw.get("description_text") or ""),
        at=parse_time(str(raw["created_at"])),
        attachments=len(raw.get("attachments") or []),
    )
    convs = sorted(
        (c for c in client.conversations(ticket_id) if not c.get("private")),
        key=lambda c: str(c["created_at"]),
    )
    messages = (first, *(_message(c, requester_id, agents, requester_name) for c in convs))
    others = [c for c in directory.contacts(company.id) if int(c.get("id") or 0) != requester_id]
    known = KnownValues(
        people=_strings([requester_name, *agents.values()]),
        emails=_strings([requester.get("email"), *(requester.get("other_emails") or [])]),
        phones=_strings([requester.get("phone"), requester.get("mobile")]),
        companies=_strings([company.name]),
        contacts=_strings(_name(c) for c in others),
    )
    return TicketView(
        id=int(raw["id"]),
        company_id=company.id,
        subject=str(raw.get("subject") or ""),
        status=int(raw.get("status") or 0),
        created_at=first.at,
        requester_name=requester_name,
        messages=messages,
        known=known,
    )


def week_ticket_ids(client: FreshdeskClient, company: Company, monday: date, tz: str) -> list[int]:
    """Open and Pending tickets of the company created in the week, oldest first."""
    start, end = week_window(monday, tz)
    rows = [
        t
        for t in client.company_tickets(company.id, start)
        if t.get("company_id") == company.id and in_week(t, start, end)
    ]
    rows.sort(key=lambda t: str(t["created_at"]))
    return [int(t["id"]) for t in rows]
