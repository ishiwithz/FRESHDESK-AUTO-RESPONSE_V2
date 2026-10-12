"""The review page (spec section 4.3): 127.0.0.1 only, a CSRF token and an Origin check on
every POST, since Approve writes to Freshdesk."""

from __future__ import annotations

import secrets
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from reply_assistant.desk import RATINGS, Desk, DeskError, TicketState
from reply_assistant.freshdesk import FreshdeskError
from reply_assistant.markdown import to_html
from reply_assistant.tickets import last_monday

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

STATE_LABELS = {
    "fetched": "Not drafted",
    "waiting_on_client": "Waiting on client",
    "drafting": "Drafting…",
    "ready": "Draft ready",
    "rewriting": "Rewriting…",
    "posting": "Posting…",
    "posted": "Approved → Posted ✓",
    "post_failed": "Post failed",
    "write_manually": "Write manually",
    "failed": "Draft failed",
    "stale": "Changed — draft again",
    "approved_demo": "Approved (demo, not posted)",
}
RATING_LABELS = {"usable": "Usable as is", "small_edits": "Small edits", "not_usable": "Not usable"}


def create_app(desk: Desk, *, port: int) -> FastAPI:
    app = FastAPI(title="Reply assistant", docs_url=None, redoc_url=None, openapi_url=None)
    token = secrets.token_urlsafe(32)
    origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    tz = ZoneInfo(desk.settings.tz)

    async def guard(request: Request) -> None:
        origin = request.headers.get("origin")
        if origin is None:
            referer = request.headers.get("referer")
            if referer:
                parts = urlsplit(referer)
                origin = f"{parts.scheme}://{parts.netloc}"
        if origin is not None and origin not in origins:
            raise HTTPException(403, "foreign origin")
        form = await request.form()
        sent = form.get("csrf")
        if not isinstance(sent, str) or not secrets.compare_digest(sent, token):
            raise HTTPException(403, "missing or wrong CSRF token")

    guarded = [Depends(guard)]

    def back(ticket_id: int | None = None, error: str | None = None) -> RedirectResponse:
        if error:
            desk.last_error = error
        url = f"/?ticket={ticket_id}" if ticket_id else "/"
        return RedirectResponse(url, status_code=303)

    def view(ticket: TicketState) -> dict[str, Any]:
        prepared = ticket.prepared
        session = prepared.session if prepared else None
        latest = ticket.latest
        reply_html = None
        if latest is not None and session is not None and latest.masked_reply:
            reply_html = Markup(to_html(session.unmask(latest.masked_reply)))
        versions = []
        for d in ticket.drafts:
            unmasked = session.unmask(d.masked_reply) if session else d.masked_reply
            comment = d.comment.removeprefix("Reviewer's comment:\n") if d.comment else None
            versions.append(
                {
                    "draft": d,
                    "html": Markup(to_html(unmasked)),
                    "comment": session.unmask(comment) if session and comment else comment,
                }
            )
        return {
            "t": ticket,
            "label": STATE_LABELS.get(ticket.state, ticket.state),
            "subject": session.unmask(ticket.subject_masked) if session else ticket.subject_masked,
            "messages": prepared.view.messages if prepared else [],
            "masked": "\n\n".join(p.text for p in prepared.parts) if prepared else "",
            "attachments": prepared.view.attachments if prepared else 0,
            "attachment_names": prepared.view.attachment_names if prepared else (),
            "reply_html": reply_html,
            "notes": session.unmask(latest.notes) if latest and session else "",
            "versions": versions,
        }

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, ticket: int | None = None) -> HTMLResponse:
        companies, company_error = [], None
        try:
            companies = desk.companies()
        except (DeskError, FreshdeskError, RuntimeError) as exc:
            company_error = str(exc)
        tickets = sorted(desk.tickets.values(), key=lambda t: t.created_at)
        selected = desk.tickets.get(ticket) if ticket else (tickets[0] if tickets else None)
        today = datetime.now(tz).date()
        week = desk.week or last_monday(today)
        error, desk.last_error = desk.last_error, None
        return TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {
                "csrf": token,
                "companies": companies,
                "company_error": company_error,
                "company_id": desk.company_id,
                "week": week.isoformat(),
                "busy": desk.busy,
                "error": error,
                "counters": desk.counters(),
                "tickets": [view(t) for t in tickets],
                "selected": view(selected) if selected else None,
                "ratings": [(r, RATING_LABELS[r]) for r in RATINGS],
                "rating_labels": RATING_LABELS,
                "to_draft": len(desk.to_draft()),
            },
        )

    @app.post("/fetch", dependencies=guarded)
    def fetch(
        company_id: Annotated[int, Form()],
        week: Annotated[str, Form()],
    ) -> Any:
        try:
            monday = date.fromisoformat(week)
        except ValueError:
            return back(error="Pick a week")
        monday = monday.fromordinal(monday.toordinal() - monday.weekday())
        try:
            desk.fetch(company_id, monday)
        except (DeskError, FreshdeskError) as exc:
            return back(error=str(exc))
        return back()

    @app.post("/demo", dependencies=guarded)
    def demo(
        subject: Annotated[str, Form()] = "",
        description: Annotated[str, Form()] = "",
        requester_name: Annotated[str, Form()] = "",
        requester_email: Annotated[str, Form()] = "",
        files: Annotated[list[UploadFile] | None, File()] = None,
    ) -> Any:
        names = tuple(f.filename for f in files or [] if f.filename)  # names only; never read
        try:
            ticket_id = desk.add_demo(subject, description, requester_name, requester_email, names)
        except DeskError as exc:
            return back(error=str(exc))
        return back(ticket_id)

    @app.post("/draft-all", dependencies=guarded)
    def draft_all() -> Any:
        try:
            desk.draft_all()
        except DeskError as exc:
            return back(error=str(exc))
        return back()

    @app.post("/tickets/{ticket_id}/draft", dependencies=guarded)
    def draft_one(ticket_id: int) -> Any:
        try:
            desk.draft_one(ticket_id)
        except DeskError as exc:
            return back(ticket_id, str(exc))
        return back(ticket_id)

    @app.post("/tickets/{ticket_id}/approve", dependencies=guarded)
    def approve(ticket_id: int) -> Any:
        try:
            desk.approve(ticket_id)
        except DeskError as exc:
            return back(ticket_id, str(exc))
        return back(ticket_id)

    @app.post("/tickets/{ticket_id}/reject", dependencies=guarded)
    def reject(ticket_id: int, comment: Annotated[str, Form()] = "") -> Any:
        try:
            desk.reject(ticket_id, comment)
        except DeskError as exc:
            return back(ticket_id, str(exc))
        return back(ticket_id)

    @app.post("/tickets/{ticket_id}/rate", dependencies=guarded)
    def rate(ticket_id: int, rating: Annotated[str, Form()]) -> Any:
        try:
            desk.rate(ticket_id, rating)
        except DeskError as exc:
            return back(ticket_id, str(exc))
        return back(ticket_id)

    return app
