"""The review page (spec section 4.3): 127.0.0.1 only, a CSRF token and an Origin check on
every POST, since Approve writes to Freshdesk."""

from __future__ import annotations

import csv
import io
import secrets
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from reply_assistant.desk import Desk, DeskError, TicketState
from reply_assistant.drafting import REPLY_GREETING
from reply_assistant.freshdesk import FreshdeskError
from reply_assistant.markdown import to_html
from reply_assistant.tickets import last_monday

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

STATE_LABELS = {
    "fetched": "Not drafted",
    "waiting_on_client": "Waiting on client",
    "drafting": "Drafting…",
    "ready": "Draft ready",
    "posting": "Posting…",
    "posted": "Reviewed → Posted ✓",
    "post_failed": "Post failed",
    "failed": "Draft failed",
    "stale": "Changed — draft again",
    "reviewed_demo": "Reviewed (demo, not posted)",
}
RATING_LABELS = {
    "approved_as_is": "Approved as-is",
    "approved_with_edits": "Approved with edits",
    "rejected": "Rejected",
}
# The columns of reviews.csv: the keys of a line of reviews.jsonl, in the order Desk writes them.
REVIEW_COLUMNS = (
    "at",
    "ticket_id",
    "demo",
    "rating",
    "draft_version",
    "kind",
    "confidence",
    "reason_masked",
    "note_id",
    "cost_usd",
)
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")  # a spreadsheet would run a cell starting so
UTF8_BOM = "\N{ZERO WIDTH NO-BREAK SPACE}"  # starts the CSV so that Excel reads it as UTF-8
NO_DRAFT_REASON = "No usable draft"  # pre-filled in the reject box when the AI gave no text


def percent(count: int, total: int) -> str:
    """`count` of `total` as a whole percentage, halves rounded up; an en dash when `total` is 0."""
    return f"{(200 * count + total) // (2 * total)}%" if total else "\N{EN DASH}"


def safe_cell(value: Any) -> Any:
    """A CSV cell that a spreadsheet will not run as a formula (the reason is typed by a person)."""
    if isinstance(value, str) and value.startswith(FORMULA_STARTS):
        return "'" + value
    return value


def pilot_line(accuracy: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The figures of the header line: live reviews with the share of each rating, and the number
    of demo reviews, which are counted apart."""
    live = accuracy["live"]
    total = live["reviewed"]
    return {
        "reviewed": total,
        "as_is": percent(live["approved_as_is"], total),
        "edits": percent(live["approved_with_edits"], total),
        "rejected": percent(live["rejected"], total),
        "demo": accuracy["demo"]["reviewed"],
    }


def unmasked(ticket: TicketState, text: str) -> str:
    """`text` with the real values put back, while the ticket's mask session is loaded."""
    return ticket.prepared.session.unmask(text) if ticket.prepared else text


def ticket_row(ticket: TicketState) -> dict[str, Any]:
    """What the ticket list needs."""
    return {
        "t": ticket,
        "label": STATE_LABELS.get(ticket.state, ticket.state),
        "subject": unmasked(ticket, ticket.subject_masked),
    }


def ticket_view(ticket: TicketState) -> dict[str, Any]:
    """What the page needs for the selected ticket. Every text is unmasked when the session is
    loaded and masked after a restart; the template escapes it (the Markdown is escaped by
    `to_html`)."""
    prepared, latest = ticket.prepared, ticket.latest
    session = prepared.session if prepared else None
    draft = unmasked(ticket, latest.masked_reply) if latest else ""
    final = unmasked(ticket, ticket.final_masked) if ticket.final_masked else ""
    no_draft = latest is not None and not latest.masked_reply  # nothing to approve, only to reject
    reviewed_at = (ticket.reviewed_at or "")[:16].replace("T", " ")
    return {
        **ticket_row(ticket),
        "messages": prepared.view.messages if prepared else [],
        "masked": "\n\n".join(p.text for p in prepared.parts) if prepared else "",
        "attachments": prepared.view.attachments if prepared else 0,
        "attachment_names": prepared.view.attachment_names if prepared else (),
        "can_review": ticket.state == "ready" and prepared is not None and latest is not None,
        "no_draft": no_draft,
        "edit_text": draft,  # the edit box holds the whole draft
        "reply_start": f"{REPLY_GREETING}\n\n",
        "reason_start": NO_DRAFT_REASON if no_draft else "",
        "draft_html": Markup(to_html(draft)) if draft else None,
        "draft_masked": session is None,
        "final_html": Markup(to_html(final)) if final else None,
        "reason": unmasked(ticket, ticket.reason_masked) if ticket.reason_masked else "",
        "reviewed_at": reviewed_at,
        "notes": session.unmask(latest.notes) if latest and session else "",
    }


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
                "pilot": pilot_line(desk.accuracy()),
                "tickets": [ticket_row(t) for t in tickets],
                "selected": ticket_view(selected) if selected else None,
                "rating_labels": RATING_LABELS,
                "to_draft": len(desk.to_draft()),
            },
        )

    @app.get("/reviews.csv")
    def reviews_csv() -> Response:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(REVIEW_COLUMNS)
        for entry in desk.review_entries():
            writer.writerow(safe_cell(entry.get(column)) for column in REVIEW_COLUMNS)
        return Response(
            UTF8_BOM + out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="reviews.csv"'},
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
    def approve(ticket_id: int, text: Annotated[str, Form()] = "") -> Any:
        try:
            desk.approve(ticket_id, text)
        except DeskError as exc:
            return back(ticket_id, str(exc))
        return back(ticket_id)

    @app.post("/tickets/{ticket_id}/reject", dependencies=guarded)
    def reject(
        ticket_id: int,
        reason: Annotated[str, Form()] = "",
        reply: Annotated[str, Form()] = "",
    ) -> Any:
        try:
            desk.reject(ticket_id, reason, reply)
        except DeskError as exc:
            return back(ticket_id, str(exc))
        return back(ticket_id)

    @app.post("/tickets/{ticket_id}/retry", dependencies=guarded)
    def retry(ticket_id: int) -> Any:
        try:
            desk.retry_post(ticket_id)
        except DeskError as exc:
            return back(ticket_id, str(exc))
        return back(ticket_id)

    return app
