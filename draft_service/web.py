"""The operator page (decisions 5 and 6): load, filter by company, read, draft, send.

Local only: the server binds to 127.0.0.1, requests for any other host name are refused, and
every POST needs the form token of this process, so another web site open in the same browser
cannot make it draft or send. Tickets and drafts live in memory only (decision 10).

The only Freshdesk write is `add_private_note`, on the Send click, with the draft held here —
never with text that came from the browser. The steps themselves are in `desk.py`.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from draft_service.auto import AutoConfig, AutoDrafter, AutoRecord
from draft_service.desk import (
    EXPECTED,
    AlreadyHandledError,
    Board,
    Desk,
    Services,
    problem,
)
from draft_service.drafting import Blocked, Draft
from draft_service.freshdesk import FreshdeskError
from draft_service.note import note_text
from draft_service.tickets import TicketView

__all__ = ["HOST", "Board", "Services", "create_app"]

log = logging.getLogger(__name__)

HOST = "127.0.0.1"
_TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
_NO_COMPANY = "none"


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


@dataclass(frozen=True)
class AutoView:
    """The Automatic drafting card: times in the page's zone, records newest first."""

    enabled: bool
    companies: tuple[str, ...]
    missing: list[str]
    interval_minutes: int
    window_hours: int
    running: bool
    last_run: datetime | None
    last_counts: dict[str, int]
    last_error: str | None
    next_run: datetime | None
    attention: list[AutoRecord]
    posted: list[AutoRecord]
    no_automation_agents: bool  # nothing can be drafted: the acknowledgement is never found


def auto_view(drafter: AutoDrafter, zone: ZoneInfo, automation_agents: tuple[str, ...]) -> AutoView:
    last = drafter.last_run
    next_run = drafter.next_run
    return AutoView(
        enabled=drafter.enabled,
        companies=drafter.config.companies,
        missing=drafter.missing,
        interval_minutes=drafter.config.interval_minutes,
        window_hours=drafter.config.window_hours,
        running=drafter.running,
        last_run=last.started_at.astimezone(zone) if last else None,
        last_counts=dict(last.counts) if last else {},
        last_error=last.error if last else None,
        next_run=next_run.astimezone(zone) if next_run else None,
        attention=[replace(r, at=r.at.astimezone(zone)) for r in drafter.attention()],
        posted=[replace(r, at=r.at.astimezone(zone)) for r in drafter.posted()],
        no_automation_agents=drafter.enabled and not automation_agents,
    )


def create_app(services: Services, auto: AutoConfig | None = None) -> FastAPI:
    """The page; `auto` lists the companies drafted automatically (off when None or empty)."""
    app = FastAPI(title="Reply drafting", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[HOST, "localhost"])
    board = Board()
    desk = Desk(services, board)
    drafter = AutoDrafter(desk, auto or AutoConfig())
    zone = ZoneInfo(services.tz)
    app.state.board = board
    app.state.desk = desk
    app.state.auto = drafter

    async def checked_token(request: Request) -> None:
        form = parse_qs((await request.body()).decode("utf-8", "replace"))
        given = (form.get("token") or [""])[0]
        if not secrets.compare_digest(given, board.token):
            raise HTTPException(403, "This form is out of date. Reload the page and try again.")

    def listed(ticket_id: int) -> TicketView:
        ticket = board.details.get(ticket_id) or (board.tickets or {}).get(ticket_id)
        if ticket is None:
            raise HTTPException(404, "This ticket is not in the loaded list.")
        return ticket

    def back(ticket_id: int) -> RedirectResponse:
        return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, company: str = "") -> HTMLResponse:
        error = None
        if board.tickets is None:
            try:
                desk.reload()
            except EXPECTED as exc:
                log.error("ticket load failed", extra={"outcome": "load_failed"})
                error = problem(exc)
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
            "auto": auto_view(drafter, zone, services.automation_agents),
        }
        return _TEMPLATES.TemplateResponse(request, "index.html", context)

    @app.post("/auto/run", dependencies=[Depends(checked_token)])
    def run_now() -> RedirectResponse:
        """Run automatic drafting now, in the background; the page shows it as running."""
        drafter.start_run()
        return RedirectResponse("/", status_code=303)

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
            ticket = desk.detail(ticket_id)
        except EXPECTED as exc:
            message = message or problem(exc)
        result = board.results.get(ticket_id)
        context = {
            "ticket": ticket,
            "draft": result if isinstance(result, Draft) else None,
            "note": note_text(result.text) if isinstance(result, Draft) else None,
            "blocked": result.reason if isinstance(result, Blocked) else None,
            "note_id": board.sent.get(ticket_id),
            "message": message,
            "token": board.token,
            "auto": drafter.records.get(ticket_id),
        }
        return _TEMPLATES.TemplateResponse(request, "ticket.html", context)

    @app.post("/tickets/{ticket_id}/draft", dependencies=[Depends(checked_token)])
    def draft(ticket_id: int) -> RedirectResponse:
        listed(ticket_id)
        with board.lock:
            if ticket_id in board.sent:
                return back(ticket_id)
            try:
                desk.detail(ticket_id)
                conversations = services.freshdesk.conversations(ticket_id)
                reason = desk.taken(ticket_id, conversations)
                if reason:
                    board.messages[ticket_id] = reason
                    return back(ticket_id)
                desk.draft(ticket_id, conversations)
            except EXPECTED as exc:
                log.error("draft failed", extra={"ticket_id": ticket_id, "outcome": "draft_failed"})
                board.messages[ticket_id] = problem(exc)
        return back(ticket_id)

    @app.post("/tickets/{ticket_id}/send", dependencies=[Depends(checked_token)])
    def send(ticket_id: int) -> RedirectResponse:
        listed(ticket_id)
        with board.lock:
            result = board.results.get(ticket_id)
            if ticket_id in board.sent or not isinstance(result, Draft):
                return back(ticket_id)  # a second click, or nothing valid to send
            try:
                desk.post(ticket_id, result)
            except AlreadyHandledError as exc:
                board.messages[ticket_id] = str(exc)
            except FreshdeskError as exc:
                log.error("note failed", extra={"ticket_id": ticket_id, "outcome": "note_failed"})
                board.messages[ticket_id] = (
                    f"{problem(exc)} Check the ticket in Freshdesk before sending again."
                )
        return back(ticket_id)

    return app
