"""The reply desk: tickets of the demo company, their drafts, approvals and the audit log.

Disk holds masked text only (spec section 4.4): `state.json` (drafts, statuses, ratings) and the
append-only `audit.jsonl` of Freshdesk writes. The mask sessions, which hold the real values, live
in memory; after a restart, Fetch rebuilds them and keeps a ticket's drafts when its masked text
is unchanged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from kb_core.ai import AIClient, AIError
from kb_core.config import Settings
from kb_core.masking import PiiMasker
from kb_core.masking.known import KnownValues
from reply_assistant import drafting
from reply_assistant.drafting import Draft, Prepared, Searcher
from reply_assistant.freshdesk import Company, FreshdeskClient, FreshdeskError
from reply_assistant.markdown import to_html
from reply_assistant.tickets import (
    Directory,
    Message,
    TicketView,
    load_ticket,
    week_ticket_ids,
)

log = logging.getLogger(__name__)

NOTE_LABEL = "AI draft, approved for engineer use. Check before sending to the client."
MAX_REJECTIONS = 3
RATINGS = ("usable", "small_edits", "not_usable")

type State = Literal[
    "fetched",
    "waiting_on_client",
    "drafting",
    "ready",
    "rewriting",
    "posting",
    "posted",
    "post_failed",
    "write_manually",
    "failed",
    "stale",
    "approved_demo",
]


class DeskError(RuntimeError):
    """An action that cannot be done now; the message is shown on the page."""


@dataclass
class TicketState:
    id: int
    company_id: int
    subject_masked: str
    status_name: str
    created_at: str
    state: State = "fetched"
    drafts: list[Draft] = field(default_factory=list)
    rejections: int = 0
    rating: str | None = None  # of the first draft
    note_id: int | None = None
    posted_version: int | None = None
    source_hash: str = ""
    error: str | None = None
    demo: bool = False  # typed in on the page; never in Freshdesk, never stored
    # memory only, never stored
    prepared: Prepared | None = field(default=None, repr=False)
    warnings: list[tuple[str, str]] = field(default_factory=list, repr=False)

    @property
    def latest(self) -> Draft | None:
        return self.drafts[-1] if self.drafts else None

    def stored(self) -> dict[str, Any]:
        skip = {"prepared", "warnings", "drafts"}
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in skip}
        data["drafts"] = [asdict(d) for d in self.drafts]
        return data

    @classmethod
    def load(cls, data: dict[str, Any]) -> TicketState:
        drafts = [Draft(**d) for d in data.pop("drafts", [])]
        state = cls(**data, drafts=drafts)
        if state.state in ("drafting", "rewriting", "posting"):
            state.state = "failed" if state.state != "posting" else "post_failed"
            state.error = "interrupted by a restart"
        return state


class Desk:
    def __init__(
        self,
        settings: Settings,
        *,
        freshdesk: Callable[[], FreshdeskClient],
        ai: Callable[[], AIClient],
        masker: Callable[[], PiiMasker],
        searcher: Searcher,
        background: bool = True,
    ) -> None:
        self.settings = settings
        self._freshdesk = freshdesk
        self._ai = ai
        self._masker = masker
        self._searcher = searcher
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=1) if background else None
        self._busy: str | None = None
        self.last_error: str | None = None
        self._companies: list[Company] | None = None
        self.company_id: int | None = None
        self.week: date | None = None
        self.tickets: dict[int, TicketState] = {}
        self._dir = settings.reply_data_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._load()

    # ---- storage -------------------------------------------------------------------------

    @property
    def _state_file(self) -> Path:
        return self._dir / "state.json"

    @property
    def audit_file(self) -> Path:
        return self._dir / "audit.jsonl"

    def _load(self) -> None:
        if not self._state_file.is_file():
            return
        data = json.loads(self._state_file.read_text(encoding="utf-8"))
        self.company_id = data.get("company_id")
        self.week = date.fromisoformat(data["week"]) if data.get("week") else None
        for item in data.get("tickets", []):
            ticket = TicketState.load(item)
            self.tickets[ticket.id] = ticket

    def _save(self) -> None:
        with self._lock:
            data = {
                "company_id": self.company_id,
                "week": self.week.isoformat() if self.week else None,
                "tickets": [t.stored() for t in self.tickets.values() if not t.demo],
            }
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self._state_file)

    def _audit(self, ticket: TicketState, body: str, result: str, **extra: Any) -> None:
        entry = {
            "at": datetime.now(UTC).isoformat(),
            "ticket_id": ticket.id,
            "draft_version": ticket.latest.version if ticket.latest else None,
            "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
            "result": result,
            **extra,
        }
        with self.audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def audit_entries(self) -> list[dict[str, Any]]:
        if not self.audit_file.is_file():
            return []
        lines = self.audit_file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    # ---- jobs ----------------------------------------------------------------------------

    @property
    def busy(self) -> str | None:
        return self._busy

    def _run(self, label: str, job: Callable[[], None]) -> Future[None] | None:
        with self._lock:
            if self._busy:
                raise DeskError(f"Please wait: {self._busy}")
            self._busy = label
            self.last_error = None

        def wrapped() -> None:
            try:
                job()
            except Exception as exc:
                log.exception("job failed", extra={"job": label})
                self.last_error = f"{label} failed: {exc}"
            finally:
                with self._lock:
                    self._busy = None
                self._save()

        if self._pool is None:
            wrapped()
            return None
        return self._pool.submit(wrapped)

    # ---- companies -----------------------------------------------------------------------

    def companies(self) -> list[Company]:
        """The demo companies only (REPLY_COMPANIES), looked up by name in Freshdesk."""
        if self._companies is None:
            names = self.settings.reply_companies
            if not names:
                raise DeskError("REPLY_COMPANIES is not set in .env")
            client = self._freshdesk()
            try:
                self._companies = client.companies_named(names)
            finally:
                client.close()
            if not self._companies:
                self._companies = None
                raise DeskError(f"No Freshdesk company is named {', '.join(names)}")
        return self._companies

    def _company(self, company_id: int) -> Company:
        for company in self.companies():
            if company.id == company_id:
                return company
        raise DeskError("That company is not enabled for this demo (REPLY_COMPANIES)")

    # ---- fetch ---------------------------------------------------------------------------

    def fetch(self, company_id: int, monday: date) -> Future[None] | None:
        company = self._company(company_id)
        return self._run(f"Fetching {company.name}", lambda: self._fetch(company, monday))

    def _fetch(self, company: Company, monday: date) -> None:
        client = self._freshdesk()
        masker = self._masker()
        try:
            ids = week_ticket_ids(client, company, monday, self.settings.tz)
            with self._lock:
                if (self.company_id, self.week) != (company.id, monday):
                    self.tickets = {
                        k: t
                        for k, t in self.tickets.items()
                        if t.company_id == company.id or t.demo
                    }
                self.company_id, self.week = company.id, monday
            directory = Directory(client)
            for ticket_id in ids:
                view = load_ticket(client, directory, ticket_id, company)
                prepared = drafting.prepare(view, masker)
                self._attach(prepared)
                self._save()
            with self._lock:
                for ticket_id in [k for k in self.tickets if k not in ids]:
                    if not self.tickets[ticket_id].drafts and not self.tickets[ticket_id].demo:
                        del self.tickets[ticket_id]
        finally:
            client.close()
        log.info("fetched", extra={"company_id": company.id, "tickets": len(ids)})

    def _attach(self, prepared: Prepared) -> None:
        view = prepared.view
        with self._lock:
            ticket = self.tickets.get(view.id)
            if ticket is None:
                ticket = self.tickets[view.id] = TicketState(
                    id=view.id,
                    company_id=view.company_id,
                    subject_masked=prepared.parts[0].text.removeprefix("Subject: "),
                    status_name=view.status_name,
                    created_at=view.created_at.isoformat(),
                    source_hash=prepared.source_hash,
                )
            ticket.prepared = prepared
            ticket.status_name = view.status_name
            if ticket.drafts and ticket.source_hash != prepared.source_hash:
                if ticket.state not in ("posted",):
                    ticket.state = "stale"
                    ticket.error = "the ticket changed since it was drafted; draft it again"
            elif not ticket.drafts:
                ticket.state = "waiting_on_client" if view.waiting_on_client else "fetched"
            ticket.source_hash = prepared.source_hash
            if ticket.latest and ticket.latest.masked_reply:
                ticket.warnings = drafting.warnings(prepared.session, ticket.latest.masked_reply)

    # ---- demo tickets --------------------------------------------------------------------

    def add_demo(
        self,
        subject: str,
        description: str,
        requester_name: str = "",
        requester_email: str = "",
        attachments: tuple[str, ...] = (),
    ) -> int:
        """A ticket typed in on the page, masked and drafted like a Freshdesk one. It has a
        negative id, stays in memory only and is never posted. Attachments are listed by name
        and never read or sent to the model."""
        if not description.strip():
            raise DeskError("A demo ticket needs a description")
        with self._lock:
            ticket_id = min([0, *self.tickets]) - 1
        view = TicketView(
            id=ticket_id,
            company_id=0,
            subject=subject.strip() or "(no subject)",
            status=2,
            created_at=datetime.now(UTC),
            requester_name=requester_name.strip(),
            messages=(
                Message(
                    author="client",
                    name=requester_name.strip(),
                    body=description.strip(),
                    at=datetime.now(UTC),
                    attachments=len(attachments),
                ),
            ),
            known=KnownValues(
                people=tuple(n for n in [requester_name.strip()] if n),
                emails=tuple(e for e in [requester_email.strip()] if e),
            ),
            attachment_names=attachments,
        )

        def job() -> None:
            prepared = drafting.prepare(view, self._masker())
            self._attach(prepared)
            ticket = self.tickets[ticket_id]
            ticket.demo = True
            self._draft_many([ticket])

        self._run(f"Drafting demo ticket {ticket_id}", job)
        return ticket_id

    # ---- draft ---------------------------------------------------------------------------

    def _ticket(self, ticket_id: int) -> TicketState:
        ticket = self.tickets.get(ticket_id)
        if ticket is None:
            raise DeskError(f"Ticket {ticket_id} is not on the page")
        return ticket

    def to_draft(self) -> list[TicketState]:
        return [
            t
            for t in self.tickets.values()
            if t.prepared is not None and t.state in ("fetched", "failed", "stale")
        ]

    def draft_all(self) -> Future[None] | None:
        todo = self.to_draft()
        if not todo:
            raise DeskError("Nothing to draft: fetch first, or every ticket has a draft")
        return self._run("Drafting", lambda: self._draft_many(todo))

    def draft_one(self, ticket_id: int) -> Future[None] | None:
        ticket = self._ticket(ticket_id)
        if ticket.prepared is None:
            raise DeskError("Fetch again first: the ticket is not loaded since the restart")
        if ticket.state in ("posted", "posting", "write_manually"):
            raise DeskError("This ticket cannot be drafted again")
        return self._run(f"Drafting #{ticket_id}", lambda: self._draft_many([ticket]))

    def _draft_many(self, tickets: list[TicketState]) -> None:
        ai = self._ai()
        for ticket in tickets:
            assert ticket.prepared is not None
            with self._lock:
                ticket.state, ticket.error = "drafting", None
                ticket.drafts, ticket.rejections, ticket.rating = [], 0, None
            try:
                made = drafting.draft(ticket.prepared, ai, self._searcher, self.settings)
            except (AIError, FreshdeskError) as exc:
                with self._lock:
                    ticket.state, ticket.error = "failed", str(exc)
                continue
            self._store_draft(ticket, made)

    def _store_draft(self, ticket: TicketState, made: Draft) -> None:
        assert ticket.prepared is not None
        with self._lock:
            ticket.drafts.append(made)
            ticket.state = "ready"
            ticket.warnings = (
                drafting.warnings(ticket.prepared.session, made.masked_reply)
                if made.masked_reply
                else []
            )
        self._save()

    # ---- review --------------------------------------------------------------------------

    def reject(self, ticket_id: int, comment: str) -> Future[None] | None:
        ticket = self._ticket(ticket_id)
        if not comment.strip():
            raise DeskError("A rejection needs a comment")
        if ticket.state != "ready" or ticket.latest is None:
            raise DeskError("Only a ready draft can be rejected")
        prepared = ticket.prepared
        if prepared is None:
            raise DeskError("Fetch again first: the ticket is not loaded since the restart")
        with self._lock:
            ticket.rejections += 1
            if ticket.rejections >= MAX_REJECTIONS:
                ticket.state = "write_manually"
                self._save()
                return None
            ticket.state = "rewriting"
        previous = ticket.latest

        def job() -> None:
            masked = prepared.session.mask(f"Reviewer's comment:\n{comment.strip()}")
            try:
                made = drafting.draft(
                    prepared,
                    self._ai(),
                    self._searcher,
                    self.settings,
                    version=previous.version + 1,
                    previous=previous,
                    comment=masked,
                )
            except AIError as exc:
                with self._lock:
                    ticket.state, ticket.error = "ready", f"rewrite failed: {exc}"
                return
            self._store_draft(ticket, made)

        return self._run(f"Rewriting #{ticket_id}", job)

    def rate(self, ticket_id: int, rating: str) -> None:
        if rating not in RATINGS:
            raise DeskError("Unknown rating")
        ticket = self._ticket(ticket_id)
        if not ticket.drafts:
            raise DeskError("Nothing to rate yet")
        with self._lock:
            ticket.rating = rating
        self._save()

    def note_html(self, ticket: TicketState) -> str:
        """The note body: the label line and the unmasked draft as HTML."""
        assert ticket.prepared is not None and ticket.latest is not None
        reply = ticket.prepared.session.unmask(ticket.latest.masked_reply)
        return f"<p><em>{NOTE_LABEL}</em></p>{to_html(reply)}"

    def approve(self, ticket_id: int) -> int | None:
        """Post the latest draft as a private note, once. Returns the note id; a demo ticket is
        only marked approved (it is not in Freshdesk) and returns None."""
        ticket = self._ticket(ticket_id)
        with self._lock:
            if ticket.note_id is not None:
                return ticket.note_id
            draft = ticket.latest
            if ticket.state != "ready" and ticket.state != "post_failed":
                raise DeskError("Only a ready draft can be approved")
            if draft is None or draft.blocked:
                raise DeskError(f"Approve is blocked: {draft.blocked if draft else 'no draft'}")
            if ticket.prepared is None:
                raise DeskError("Fetch again first: the ticket is not loaded since the restart")
            if ticket.demo:
                ticket.state, ticket.posted_version = "approved_demo", draft.version
                return None
            ticket.state = "posting"
        body = self.note_html(ticket)
        client = self._freshdesk()
        try:
            note_id = client.add_private_note(ticket.id, body)
        except FreshdeskError as exc:
            with self._lock:
                ticket.state, ticket.error = "post_failed", str(exc)
            self._audit(ticket, body, "failed", http_status=exc.status_code)
            self._save()
            raise DeskError(str(exc)) from exc
        finally:
            client.close()
        with self._lock:
            ticket.note_id, ticket.posted_version = note_id, draft.version
            ticket.state, ticket.error = "posted", None
        self._audit(ticket, body, "posted", note_id=note_id)
        self._save()
        log.info("note posted", extra={"ticket_id": ticket.id, "note_id": note_id})
        return note_id

    # ---- counters ------------------------------------------------------------------------

    def counters(self) -> dict[str, Any]:
        tickets = list(self.tickets.values())
        drafts = [d for t in tickets for d in t.drafts]
        costs = [d.cost_usd for d in drafts if d.cost_usd is not None]
        ratings = [t.rating for t in tickets if t.rating]
        return {
            "tickets": len(tickets),
            "drafted": sum(1 for t in tickets if t.drafts),
            "posted": sum(1 for t in tickets if t.state == "posted"),
            "approved_demo": sum(1 for t in tickets if t.state == "approved_demo"),
            "rejected": sum(t.rejections for t in tickets),
            "waiting": sum(1 for t in tickets if t.state == "waiting_on_client"),
            "avg_cost": sum(costs) / len(costs) if costs else None,
            "ratings": {r: ratings.count(r) for r in RATINGS},
        }
