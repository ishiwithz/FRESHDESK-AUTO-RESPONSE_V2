"""The operator page (decisions 5 and 6): load, filter by company, read, draft, send.

Local only: the server binds to 127.0.0.1, requests for any other host name are refused, and
every POST needs the form token of this process, so another web site open in the same browser
cannot make it draft or send. Tickets and drafts live in memory only (decision 10).

The only Freshdesk write is `add_private_note`, on the Send click, with the draft held here —
never with text that came from the browser.
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from draft_service.drafting import Blocked, Draft, ReplyAgent, draft_reply
from draft_service.freshdesk import FreshdeskClient, FreshdeskError
from draft_service.note import note_html, note_text
from draft_service.tickets import (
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

HOST = "127.0.0.1"
_TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
_NO_COMPANY = "none"

ALREADY_ANSWERED = "An agent has already replied to this ticket, so no draft is needed."
ALREADY_NOTED = "This ticket already has an AI Assistant note."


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


@dataclass(frozen=True)
class CompanyOption:
    value: str
    name: str


def company_options(tickets: list[TicketView]) -> list[CompanyOption]:
    named = {str(t.company_id): t.company_name or f"Company {t.company_id}" for t in tickets}
    named.pop("None", None)
    options = [CompanyOption(value, name) for value, name in named.items()]
    options.sort(key=lambda option: option.name.casefold())
    if any(t.company_id is None for t in tickets):
        options.append(CompanyOption(_NO_COMPANY, "(No company)"))
    return options


def of_company(tickets: list[TicketView], company: str) -> list[TicketView]:
    if not company:
        return tickets
    if company == _NO_COMPANY:
        return [t for t in tickets if t.company_id is None]
    return [t for t in tickets if str(t.company_id) == company]


def _problem(exc: Exception) -> str:
    """A message for the page; our client errors hold a path and a status, never ticket text."""
    if isinstance(exc, FreshdeskError):
        return f"Freshdesk could not be reached: {exc}"
    if isinstance(exc, WeKnoraError):
        return f"WeKnora could not draft a reply: {exc}"
    return str(exc)


_EXPECTED = (FreshdeskError, WeKnoraError, MissingSettingError, MaskingUnavailableError)


def create_app(services: Services) -> FastAPI:
    app = FastAPI(title="Reply drafting", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])
    board = Board()
    zone = ZoneInfo(services.tz)
    app.state.board = board

    async def checked_token(request: Request) -> None:
        form = parse_qs((await request.body()).decode("utf-8", "replace"))
        given = (form.get("token") or [""])[0]
        if not secrets.compare_digest(given, board.token):
            raise HTTPException(403, "This form is out of date. Reload the page and try again.")

    def reload() -> None:
        since = services.now() - timedelta(days=services.lookback_days)
        if services.automation_agents:
            agent_names()  # reads the agent list, which says who the automation agents are
        tickets = load_waiting(services.freshdesk, since, board.ignored_agents)
        board.tickets = {t.id: t for t in tickets if t.id not in board.sent}
        board.loaded_at = services.now()

    def listed(ticket_id: int) -> TicketView:
        ticket = board.details.get(ticket_id) or (board.tickets or {}).get(ticket_id)
        if ticket is None:
            raise HTTPException(404, "This ticket is not in the loaded list.")
        return ticket

    def detail(ticket_id: int) -> TicketView:
        if ticket_id not in board.details:
            board.details[ticket_id] = load_ticket(services.freshdesk, ticket_id)
        return board.details[ticket_id]

    def agent_names() -> list[str]:
        if board.agent_names is None:
            agents = services.freshdesk.agents()
            names = [str((a.get("contact") or {}).get("name") or "").strip() for a in agents]
            board.agent_names = [name for name in names if name]
            board.ignored_agents, board.unknown_agents = automation_agent_ids(
                services.automation_agents, agents
            )
            if board.unknown_agents:
                log.warning(
                    "automation agents not found", extra={"entries": len(board.unknown_agents)}
                )
        return board.agent_names

    def taken(ticket_id: int, conversations: list[dict[str, object]]) -> str | None:
        """Why this ticket must not be drafted or sent any more, if so; it leaves the list."""
        reason = None
        if has_ai_note(conversations):
            reason = ALREADY_NOTED
        elif has_agent_reply(conversations, board.ignored_agents):
            reason = ALREADY_ANSWERED
        if reason and board.tickets:
            board.tickets.pop(ticket_id, None)
            board.results.pop(ticket_id, None)
        return reason

    def back(ticket_id: int) -> RedirectResponse:
        return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, company: str = "") -> HTMLResponse:
        error = None
        if board.tickets is None:
            try:
                reload()
            except _EXPECTED as exc:
                log.error("ticket load failed", extra={"outcome": "load_failed"})
                error = _problem(exc)
        tickets = list((board.tickets or {}).values())
        context = {
            "tickets": of_company(tickets, company),
            "total": len(tickets),
            "companies": company_options(tickets),
            "company": company,
            "loaded_at": board.loaded_at.astimezone(zone) if board.loaded_at else None,
            "drafted": {i for i, r in board.results.items() if isinstance(r, Draft)},
            "sent": len(board.sent),
            "error": error,
            "unknown_agents": board.unknown_agents,
            "token": board.token,
        }
        return _TEMPLATES.TemplateResponse(request, "index.html", context)

    @app.post("/refresh", dependencies=[Depends(checked_token)])
    def refresh() -> RedirectResponse:
        board.tickets = None  # the next page load reads Freshdesk again
        board.details = {i: t for i, t in board.details.items() if i in board.sent}
        return RedirectResponse("/", status_code=303)

    @app.get("/tickets/{ticket_id}", response_class=HTMLResponse)
    def ticket_page(request: Request, ticket_id: int) -> HTMLResponse:
        ticket = listed(ticket_id)
        message = board.messages.pop(ticket_id, None)
        try:
            ticket = detail(ticket_id)
        except _EXPECTED as exc:
            message = message or _problem(exc)
        result = board.results.get(ticket_id)
        context = {
            "ticket": ticket,
            "draft": result if isinstance(result, Draft) else None,
            "note": note_text(result.text) if isinstance(result, Draft) else None,
            "blocked": result.reason if isinstance(result, Blocked) else None,
            "note_id": board.sent.get(ticket_id),
            "message": message,
            "token": board.token,
        }
        return _TEMPLATES.TemplateResponse(request, "ticket.html", context)

    @app.post("/tickets/{ticket_id}/draft", dependencies=[Depends(checked_token)])
    def draft(ticket_id: int) -> RedirectResponse:
        listed(ticket_id)
        with board.lock:
            if ticket_id in board.sent:
                return back(ticket_id)
            try:
                ticket = detail(ticket_id)
                conversations = services.freshdesk.conversations(ticket_id)
                reason = taken(ticket_id, conversations)
                if reason:
                    board.messages[ticket_id] = reason
                    return back(ticket_id)
                board.results[ticket_id] = draft_reply(
                    ticket, conversations, agent_names(), services.agent, services.masker()
                )
            except _EXPECTED as exc:
                log.error("draft failed", extra={"ticket_id": ticket_id, "outcome": "draft_failed"})
                board.messages[ticket_id] = _problem(exc)
        return back(ticket_id)

    @app.post("/tickets/{ticket_id}/send", dependencies=[Depends(checked_token)])
    def send(ticket_id: int) -> RedirectResponse:
        listed(ticket_id)
        with board.lock:
            result = board.results.get(ticket_id)
            if ticket_id in board.sent or not isinstance(result, Draft):
                return back(ticket_id)  # a second click, or nothing valid to send
            try:
                reason = taken(ticket_id, services.freshdesk.conversations(ticket_id))
                if reason:
                    board.messages[ticket_id] = reason
                    return back(ticket_id)
                note_id = services.freshdesk.add_private_note(ticket_id, note_html(result.text))
            except FreshdeskError as exc:
                log.error("note failed", extra={"ticket_id": ticket_id, "outcome": "note_failed"})
                board.messages[ticket_id] = (
                    f"{_problem(exc)} Check the ticket in Freshdesk before sending again."
                )
                return back(ticket_id)
            board.sent[ticket_id] = note_id
            board.results.pop(ticket_id, None)  # the draft text is not kept after it is posted
            if board.tickets:
                board.tickets.pop(ticket_id, None)
            log.info(
                "private note posted",
                extra={"ticket_id": ticket_id, "note_id": note_id, "outcome": "sent"},
            )
        return back(ticket_id)

    return app
