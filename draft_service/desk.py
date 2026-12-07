"""What the operator page and automatic drafting share: the board in memory and the steps on it.

The steps are the same whoever runs them, so a ticket drafted automatically passes exactly the
checks of the Generate and Send buttons: the ticket is read again before a note is posted, and a
ticket an agent answered or that already has our note is never drafted or noted again.
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from draft_service.drafting import Blocked, Draft, ReplyAgent, draft_reply
from draft_service.freshdesk import FreshdeskClient, FreshdeskError
from draft_service.note import note_html
from draft_service.tickets import (
    Conversation,
    TicketView,
    automation_agent_ids,
    has_agent_reply,
    has_ai_note,
    load_ticket,
    load_waiting,
)
from draft_service.weknora import WeKnoraError
from kb_core.config import MissingSettingError
from kb_core.masking import MaskingUnavailableError, PiiMasker

log = logging.getLogger(__name__)

ALREADY_ANSWERED = "An agent has already replied to this ticket, so no draft is needed."
ALREADY_NOTED = "This ticket already has an AI Assistant note."

# Failures a step can meet that are reported, not raised to the web server or the scheduler.
EXPECTED = (FreshdeskError, WeKnoraError, MissingSettingError, MaskingUnavailableError)


class AlreadyHandledError(RuntimeError):
    """The ticket was answered or noted meanwhile; the message says which."""


@dataclass
class Services:
    freshdesk: FreshdeskClient
    agent: ReplyAgent
    masker: Callable[[], PiiMasker]  # built on first use (loading the language model is slow)
    lookback_days: int = 30
    tz: str = "Asia/Colombo"  # times on the page are shown in this zone
    automation_agents: tuple[str, ...] = ()  # e-mails or IDs whose replies do not count
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


@dataclass
class Board:
    """What the page knows, in memory only. `lock` makes draft and send one at a time."""

    tickets: dict[int, TicketView] | None = None
    loaded_at: datetime | None = None
    details: dict[int, TicketView] = field(default_factory=dict)
    results: dict[int, Draft | Blocked] = field(default_factory=dict)
    sent: dict[int, int] = field(default_factory=dict)  # ticket ID -> note ID
    messages: dict[int, str] = field(default_factory=dict)  # shown once on the ticket page
    agent_names: list[str] | None = None
    ignored_agents: frozenset[int] = frozenset()  # automation agents, by ID
    unknown_agents: list[str] = field(default_factory=list)  # entries that match no agent
    lock: threading.Lock = field(default_factory=threading.Lock)
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))


def problem(exc: Exception) -> str:
    """A message for the page; our client errors hold a path and a status, never ticket text."""
    if isinstance(exc, FreshdeskError):
        return f"Freshdesk could not be reached: {exc}"
    if isinstance(exc, WeKnoraError):
        return f"WeKnora could not draft a reply: {exc}"
    return str(exc)


class Desk:
    """The steps on the board. Callers hold `board.lock` around `draft` and `post`."""

    def __init__(self, services: Services, board: Board) -> None:
        self.services = services
        self.board = board

    def reload(self) -> None:
        """Read the waiting tickets from Freshdesk again."""
        since = self.services.now() - timedelta(days=self.services.lookback_days)
        if self.services.automation_agents:
            self.agent_names()  # reads the agent list, which says who the automation agents are
        tickets = load_waiting(self.services.freshdesk, since, self.board.ignored_agents)
        self.board.tickets = {t.id: t for t in tickets if t.id not in self.board.sent}
        self.board.loaded_at = self.services.now()

    def agent_names(self) -> list[str]:
        """Our agents' names (they are masked too); also learns who the automation agents are."""
        board = self.board
        if board.agent_names is None:
            agents = self.services.freshdesk.agents()
            names = [str((a.get("contact") or {}).get("name") or "").strip() for a in agents]
            board.agent_names = [name for name in names if name]
            board.ignored_agents, board.unknown_agents = automation_agent_ids(
                self.services.automation_agents, agents
            )
            if board.unknown_agents:
                log.warning(
                    "automation agents not found", extra={"entries": len(board.unknown_agents)}
                )
        return board.agent_names

    def detail(self, ticket_id: int) -> TicketView:
        """The ticket with its description, read from Freshdesk once."""
        if ticket_id not in self.board.details:
            self.board.details[ticket_id] = load_ticket(self.services.freshdesk, ticket_id)
        return self.board.details[ticket_id]

    def taken(self, ticket_id: int, conversations: Sequence[Conversation]) -> str | None:
        """Why this ticket must not be drafted or sent any more, if so; it leaves the list."""
        reason = None
        if has_ai_note(conversations):
            reason = ALREADY_NOTED
        elif has_agent_reply(conversations, self.board.ignored_agents):
            reason = ALREADY_ANSWERED
        if reason and self.board.tickets:
            self.board.tickets.pop(ticket_id, None)
            self.board.results.pop(ticket_id, None)
        return reason

    def draft(self, ticket_id: int, conversations: Sequence[Conversation]) -> Draft | Blocked:
        """Draft the ticket and keep the result on the board. Raises the `EXPECTED` errors."""
        result = draft_reply(
            self.detail(ticket_id),
            conversations,
            self.agent_names(),
            self.services.agent,
            self.services.masker(),
        )
        self.board.results[ticket_id] = result
        return result

    def post(self, ticket_id: int, draft: Draft) -> int:
        """Post the draft as a private note after reading the ticket again; the note ID.

        Raises `AlreadyHandledError` when an agent replied or our note is there by now, and
        `FreshdeskError` when Freshdesk fails (the note is not retried: no double posts).
        """
        reason = self.taken(ticket_id, self.services.freshdesk.conversations(ticket_id))
        if reason:
            raise AlreadyHandledError(reason)
        note_id = self.services.freshdesk.add_private_note(ticket_id, note_html(draft.text))
        self.board.sent[ticket_id] = note_id
        self.board.results.pop(ticket_id, None)  # the draft text is not kept after it is posted
        if self.board.tickets:
            self.board.tickets.pop(ticket_id, None)
        log.info(
            "private note posted",
            extra={"ticket_id": ticket_id, "note_id": note_id, "outcome": "sent"},
        )
        return note_id
