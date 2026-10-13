"""The reply desk: tickets of the demo company, their drafts, reviews and the logs.

Disk holds masked text only (spec section 4.4): `state.json` (version 2: drafts, statuses and the
review of each ticket), the append-only `reviews.jsonl` (one line per finished review, the source of
the accuracy figures) and the append-only `audit.jsonl` of Freshdesk writes. The mask sessions,
which hold the real values, live in memory; after a restart, Fetch rebuilds them and keeps a
ticket's drafts when its masked text is unchanged.

A reviewer approves a draft (as it is or edited) or rejects it with a reason and their own reply.
Either way the final text is posted as one private note, once, and rated automatically.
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
from kb_core.masking.engine import PLACEHOLDER_RE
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

RATINGS = ("approved_as_is", "approved_with_edits", "rejected")
STATE_VERSION = 2
DRAFTABLE = ("fetched", "failed", "stale", "ready")  # the states a ticket is (re)drafted from
REVIEWED = ("posted", "reviewed_demo")
# a review was made or its note is on the way: a fetch never changes the ticket and a company
# switch never drops it
HELD = (*REVIEWED, "posting", "post_failed")

type State = Literal[
    "fetched",
    "waiting_on_client",
    "drafting",
    "ready",
    "posting",
    "posted",
    "post_failed",
    "failed",
    "stale",
    "reviewed_demo",
]


class DeskError(RuntimeError):
    """An action that cannot be done now; the message is shown on the page."""


def normalise_text(text: str) -> str:
    """CRLF as LF, no trailing spaces on a line, no blank edges: a browser's textarea sends CRLF and
    may add or drop trailing whitespace, which must not make an unchanged draft look edited."""
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n")).strip()


def has_content(text: str) -> bool:
    """Whether `text` says anything besides the fixed format: its first line when it is the greeting
    and its last line when it is the signature are not content."""
    lines = normalise_text(text).split("\n")
    if lines[0] == drafting.REPLY_GREETING:
        lines = lines[1:]
    if lines and lines[-1] == drafting.REPLY_SIGNATURE:
        lines = lines[:-1]
    return bool("\n".join(lines).strip())


def _kept(ticket: TicketState) -> bool:
    """Whether a fetch must keep the ticket although it is not in the fetched company or week: a
    demo ticket, a reviewed or posting one, and any ticket whose note is already in Freshdesk."""
    return ticket.demo or ticket.note_id is not None or ticket.state in HELD


def _posted_before(item: Any) -> TicketState | None:
    """A ticket of a version 1 state file that the demo version posted, as a version 2 ticket.
    None when the item is not a posted ticket with a note id, or lacks a field we need."""
    if not isinstance(item, dict) or item.get("state") != "posted":
        return None
    numbers = [item.get(k) for k in ("id", "company_id", "note_id")]
    texts = [item.get(k) for k in ("subject_masked", "status_name", "created_at")]
    if not all(type(v) is int for v in numbers) or not all(isinstance(v, str) for v in texts):
        return None
    version, source_hash = item.get("posted_version"), item.get("source_hash")
    return TicketState(
        id=item["id"],
        company_id=item["company_id"],
        subject_masked=item["subject_masked"],
        status_name=item["status_name"],
        created_at=item["created_at"],
        state="posted",
        note_id=item["note_id"],
        posted_version=version if type(version) is int else None,
        source_hash=source_hash if isinstance(source_hash, str) else "",
    )


@dataclass
class TicketState:
    id: int
    company_id: int
    subject_masked: str
    status_name: str
    created_at: str
    state: State = "fetched"
    drafts: list[Draft] = field(default_factory=list)
    rating: str | None = None  # one of RATINGS, set when the reviewer decides
    final_masked: str | None = None  # the reviewer's final text, masked
    reason_masked: str | None = None  # why a draft was rejected, masked
    reviewed_at: str | None = None
    note_id: int | None = None
    posted_version: int | None = None
    source_hash: str = ""
    error: str | None = None
    demo: bool = False  # typed in on the page; never in Freshdesk, never stored
    # memory only, never stored
    prepared: Prepared | None = field(default=None, repr=False)
    warnings: list[tuple[str, str]] = field(default_factory=list, repr=False)
    pending_text: str | None = field(default=None, repr=False)  # the final text until it is posted

    @property
    def latest(self) -> Draft | None:
        return self.drafts[-1] if self.drafts else None

    def stored(self) -> dict[str, Any]:
        skip = {"prepared", "warnings", "drafts", "pending_text"}
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in skip}
        data["drafts"] = [asdict(d) for d in self.drafts]
        return data

    @classmethod
    def load(cls, data: dict[str, Any]) -> TicketState:
        known = {f.name for f in fields(Draft)}  # an older state.json may hold dropped fields
        drafts = [
            Draft(**{k: v for k, v in d.items() if k in known}) for d in data.pop("drafts", [])
        ]
        state = cls(**data, drafts=drafts)
        if state.state in ("drafting", "posting"):
            state.state = "failed" if state.state == "drafting" else "post_failed"
            state.error = "interrupted by a restart"
        return state

    def clear_review(self) -> None:
        self.rating = self.final_masked = self.reason_masked = self.reviewed_at = None
        self.pending_text = None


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

    @property
    def reviews_file(self) -> Path:
        return self._dir / "reviews.jsonl"

    def _load(self) -> None:
        if not self._state_file.is_file():
            return
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            # a file of the demo version (or a damaged one): set it aside and start empty, but
            # remember the notes it already posted
            self._state_file.replace(self._dir / "state.v1.json")
            log.warning("state file is not version %s; set aside as state.v1.json", STATE_VERSION)
            self._carry_over_posted(data)
            return
        self.company_id = data.get("company_id")
        self.week = date.fromisoformat(data["week"]) if data.get("week") else None
        for item in data.get("tickets", []):
            ticket = TicketState.load(item)
            self.tickets[ticket.id] = ticket

    def _carry_over_posted(self, old: Any) -> None:
        """Keep the tickets of a version 1 file that already have a note in Freshdesk, so a fetch
        cannot post a second one. They come back posted, with no drafts and no rating (no review
        line is written, so the pilot figures are unaffected). Saved at once: state.json does not
        exist until then."""
        items = old.get("tickets") if isinstance(old, dict) else None
        carried = [t for t in map(_posted_before, items) if t] if isinstance(items, list) else []
        for ticket in carried:
            self.tickets[ticket.id] = ticket
        if carried:
            log.info("posted tickets carried over from version 1", extra={"tickets": len(carried)})
            self._save()

    def _save(self) -> None:
        with self._lock:  # one writer at a time: the page and the worker both save
            data = {
                "version": STATE_VERSION,
                "company_id": self.company_id,
                "week": self.week.isoformat() if self.week else None,
                "tickets": [t.stored() for t in self.tickets.values() if not t.demo],
            }
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            tmp.replace(self._state_file)

    def _append(self, file: Path, entry: dict[str, Any]) -> None:
        with self._lock, file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

    def _read(self, file: Path) -> list[dict[str, Any]]:
        """The lines of a JSONL log, oldest first. A line that cannot be read is skipped with a
        warning: one damaged line must not take the page down."""
        with self._lock:
            if not file.is_file():
                return []
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        entries: list[dict[str, Any]] = []
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            if isinstance(entry, dict):
                entries.append(entry)
            else:
                log.warning(
                    "unreadable log line skipped", extra={"file": file.name, "line": number}
                )
        return entries

    def _audit(self, ticket: TicketState, body: str, result: str, **extra: Any) -> None:
        self._append(
            self.audit_file,
            {
                "at": datetime.now(UTC).isoformat(),
                "ticket_id": ticket.id,
                "draft_version": ticket.latest.version if ticket.latest else None,
                "rating": ticket.rating,
                "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
                "result": result,
                **extra,
            },
        )

    def audit_entries(self) -> list[dict[str, Any]]:
        return self._read(self.audit_file)

    def _log_review(self, ticket: TicketState) -> None:
        """One masked line for a finished review: a live ticket's note is posted, or a demo
        ticket's review is done. Called once per ticket."""
        draft = ticket.latest
        self._append(
            self.reviews_file,
            {
                "at": ticket.reviewed_at,
                "ticket_id": ticket.id,
                "demo": ticket.demo,
                "rating": ticket.rating,
                "draft_version": draft.version if draft else None,
                "kind": draft.kind if draft else None,
                "confidence": draft.confidence if draft else None,
                "reason_masked": ticket.reason_masked,
                "note_id": ticket.note_id,
                "cost_usd": draft.cost_usd if draft else None,
            },
        )

    def review_entries(self) -> list[dict[str, Any]]:
        """The lines of `reviews.jsonl`, oldest first."""
        return self._read(self.reviews_file)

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
                    # a reviewed ticket is kept whatever its company: dropping it would let a
                    # later fetch load it as new and post a second note
                    self.tickets = {
                        k: t
                        for k, t in self.tickets.items()
                        if t.company_id == company.id or _kept(t)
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
                    old = self.tickets[ticket_id]
                    if not (old.drafts or _kept(old)):  # a reviewed ticket is kept, drafts or not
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
            if ticket.state in HELD:
                pass  # reviewed or being posted: a refetch changes neither the state nor the hash
            else:
                if ticket.drafts and ticket.source_hash != prepared.source_hash:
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
        """Draft a ticket, or draft it again while it is `ready`. Not after a review."""
        ticket = self._ticket(ticket_id)
        if ticket.state in (*REVIEWED, "posting", "post_failed"):
            raise DeskError("This ticket has been reviewed and cannot be drafted again")
        if ticket.state not in DRAFTABLE:
            raise DeskError("This ticket cannot be drafted now")
        if ticket.prepared is None:
            raise DeskError("Fetch again first: the ticket is not loaded since the restart")
        return self._run(f"Drafting #{ticket_id}", lambda: self._draft_many([ticket]))

    def _draft_many(self, tickets: list[TicketState]) -> None:
        ai = self._ai()
        for ticket in tickets:
            assert ticket.prepared is not None
            with self._lock:
                if ticket.state not in DRAFTABLE:  # reviewed or being posted since it was queued
                    continue
                version = ticket.latest.version + 1 if ticket.latest else 1
                ticket.state, ticket.error = "drafting", None
                ticket.drafts = []
                ticket.clear_review()
            try:
                made = drafting.draft(
                    ticket.prepared, ai, self._searcher, self.settings, version=version
                )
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

    def approve(self, ticket_id: int, text: str) -> int | None:
        """Post `text`, the reviewer's final reply, as a private note, once. The rating is
        `approved_as_is` when it equals the draft (ignoring line ends and trailing spaces),
        otherwise `approved_with_edits`. Returns the note id; a demo ticket is only marked
        reviewed (it is not in Freshdesk) and returns None. A ticket already reviewed returns its
        note id again and posts nothing."""
        return self._finish(self._ticket(ticket_id), text, None)

    def reject(self, ticket_id: int, reason: str, reply: str) -> int | None:
        """Reject the draft: post the reviewer's own `reply` as the private note, and keep the
        `reason` (masked) in the review log. Needs both. A ticket already reviewed is refused."""
        return self._finish(self._ticket(ticket_id), reply, reason)

    def retry_post(self, ticket_id: int) -> int | None:
        """Post the saved review of a ticket whose post failed. After a restart the text is gone
        (it was never stored unmasked), so the ticket goes back to `ready` for a new review."""
        ticket = self._ticket(ticket_id)
        with self._lock:
            if ticket.state in REVIEWED:
                return ticket.note_id
            if ticket.state == "posting":
                raise DeskError("This ticket is being posted")
            if ticket.state != "post_failed":
                raise DeskError("There is no failed post to retry")
            text = ticket.pending_text
            if text is None:
                ticket.clear_review()
                ticket.state, ticket.error = "ready", None
                raise DeskError(
                    "The portal restarted while this note was being posted. Check the ticket "
                    "in Freshdesk for the note before you review it again."
                )
            ticket.state, ticket.error = "posting", None
        return self._post_note(ticket, text)

    def _finish(self, ticket: TicketState, text: str, reason: str | None) -> int | None:
        """The one review path: `reason` is None for an approval, the reason for a rejection.
        Under the lock the review is checked and recorded and the ticket moves to `posting` (or,
        for a demo ticket, `reviewed_demo`); no other review, retry or redraft can start from
        there, so a live ticket is posted by one caller only."""
        with self._lock:
            if ticket.state in REVIEWED:
                if reason is not None:
                    raise DeskError("Already reviewed")
                return ticket.note_id
            if ticket.state == "posting":
                raise DeskError("This ticket is being posted")
            if ticket.state == "post_failed":
                raise DeskError("The post failed earlier: use Retry post")
            if ticket.state != "ready":
                raise DeskError("Only a ready draft can be reviewed")
            if ticket.prepared is None or ticket.latest is None:
                raise DeskError("Fetch again first: the ticket is not loaded since the restart")
            session, draft = ticket.prepared.session, ticket.latest
            if reason is None and not draft.masked_reply:  # "no usable draft": nothing to approve
                raise DeskError("There is no AI draft to approve: reject it and write your reply")
            final = normalise_text(text)
            reason_text = (reason or "").strip()
            if reason is not None and not reason_text:
                raise DeskError("Say why the draft is rejected")
            if not final:
                raise DeskError(
                    "Write the reply first" if reason is not None else "The reply is empty"
                )
            if not has_content(final):  # only the greeting and the signature: nothing to post
                raise DeskError("Write the reply between the greeting and the signature")
            if reason is not None:
                rating = "rejected"
            else:
                unchanged = final == normalise_text(session.unmask(draft.masked_reply))
                if draft.blocked and unchanged:
                    raise DeskError(f"Edit the draft or reject it: {draft.blocked}")
                rating = "approved_as_is" if unchanged else "approved_with_edits"
            if PLACEHOLDER_RE.search(final) or session.stray_placeholders(final):
                raise DeskError(
                    "The reply holds a masked placeholder: remove it or write the value"
                )
            ticket.rating, ticket.error = rating, None
            ticket.reviewed_at = datetime.now(UTC).isoformat()
            ticket.final_masked = session.mask(final).text
            ticket.reason_masked = session.mask(reason_text).text if reason is not None else None
            ticket.pending_text = final
            if ticket.demo:
                ticket.state, ticket.posted_version = "reviewed_demo", draft.version
                self._log_review(ticket)
                ticket.pending_text = None
                return None
            ticket.state = "posting"
        return self._post_note(ticket, final)

    def _post_note(self, ticket: TicketState, text: str) -> int:
        """Post the final text as a private note. The ticket is in `posting`, which every other
        action refuses, so only one caller gets here. `posting` is saved first: if the portal
        stops during the call, the ticket reloads as `post_failed`, not as a ready draft that
        could be approved (and posted) a second time. As a last guard, a ticket that the audit
        log already shows as posted gets that note back and nothing is sent. On a failure the
        review stays and the post can be retried."""
        body = to_html(text)
        try:
            self._save()
            earlier = self._audited_note(ticket.id)
            note_id = earlier if earlier is not None else self._send_note(ticket.id, body)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            log.warning("note failed", extra={"ticket_id": ticket.id, "error": message})
            with self._lock:
                ticket.state, ticket.error = "post_failed", message
            status = exc.status_code if isinstance(exc, FreshdeskError) else None
            self._audit(ticket, body, "failed", http_status=status)
            self._save()
            raise DeskError(message) from exc
        if earlier is not None:
            self._adopt_note(ticket, earlier)
            return earlier
        with self._lock:
            ticket.note_id = note_id
            ticket.posted_version = ticket.latest.version if ticket.latest else None
            ticket.state, ticket.error = "posted", None
        # The note is in Freshdesk now: nothing below may turn this into an error. The state is
        # saved first; a log that cannot be written is reported and the rest still runs.
        self._tolerating("state", ticket, self._save)
        self._tolerating(
            "audit", ticket, lambda: self._audit(ticket, body, "posted", note_id=note_id)
        )
        self._tolerating("review", ticket, lambda: self._log_review(ticket))
        with self._lock:
            ticket.pending_text = None
        log.info("note posted", extra={"ticket_id": ticket.id, "note_id": note_id})
        return note_id

    def _send_note(self, ticket_id: int, body: str) -> int:
        """The one Freshdesk write. A client that fails to close must not hide the result."""
        client = self._freshdesk()
        try:
            return client.add_private_note(ticket_id, body)
        finally:
            try:
                client.close()
            except Exception:
                log.exception("freshdesk client did not close", extra={"ticket_id": ticket_id})

    def _audited_note(self, ticket_id: int) -> int | None:
        """The id of the note the audit log says was posted to this ticket, if there is one."""
        notes = [
            e.get("note_id")
            for e in self.audit_entries()
            if e.get("ticket_id") == ticket_id and e.get("result") == "posted"
        ]
        return next((n for n in reversed(notes) if type(n) is int), None)

    def _adopt_note(self, ticket: TicketState, note_id: int) -> None:
        """The audit log already holds a posted note for this ticket (state.json had forgotten
        it). The ticket becomes `posted` with that note; the text just typed was not posted, so
        its review is dropped and no review line is written."""
        with self._lock:
            ticket.clear_review()
            ticket.note_id, ticket.state, ticket.error = note_id, "posted", None
        self._tolerating("state", ticket, self._save)
        log.warning(
            "ticket already has a posted note; nothing sent",
            extra={"ticket_id": ticket.id, "note_id": note_id},
        )

    def _tolerating(self, what: str, ticket: TicketState, step: Callable[[], None]) -> None:
        try:
            step()
        except Exception:
            log.exception(
                "note posted, but the %s could not be written", what, extra={"ticket_id": ticket.id}
            )

    # ---- counters ------------------------------------------------------------------------

    def counters(self) -> dict[str, Any]:
        tickets = list(self.tickets.values())
        drafts = [d for t in tickets for d in t.drafts]
        costs = [d.cost_usd for d in drafts if d.cost_usd is not None]
        return {
            "tickets": len(tickets),
            "drafted": sum(1 for t in tickets if t.drafts),
            "posted": sum(1 for t in tickets if t.state == "posted"),
            "reviewed": sum(1 for t in tickets if t.state == "posted" and not t.demo),
            "reviewed_demo": sum(1 for t in tickets if t.state == "reviewed_demo"),
            "waiting": sum(1 for t in tickets if t.state == "waiting_on_client"),
            "avg_cost": sum(costs) / len(costs) if costs else None,
        }

    def accuracy(self) -> dict[str, dict[str, Any]]:
        """The review figures from `reviews.jsonl`, for live tickets and demo tickets apart:
        how many were reviewed, how many got each rating, and each rating's share (0 to 1; empty
        when nothing is reviewed). A live ticket counts once, by its last line; a line without a
        ticket id counts by itself. Every demo line counts: demo ids are reused after a restart."""
        entries = self.review_entries()
        last_live: dict[object, dict[str, Any]] = {}
        for number, entry in enumerate(entries):
            if not entry.get("demo"):
                ticket_id = entry.get("ticket_id")
                last_live[ticket_id if type(ticket_id) is int else ("line", number)] = entry
        demo_lines = [e for e in entries if e.get("demo")]
        out: dict[str, dict[str, Any]] = {}
        for key, counted in (("live", list(last_live.values())), ("demo", demo_lines)):
            given = [e["rating"] for e in counted if e.get("rating") in RATINGS]
            counts = {r: given.count(r) for r in RATINGS}
            shares = {r: counts[r] / len(given) for r in RATINGS} if given else {}
            out[key] = {"reviewed": len(given), **counts, "shares": shares}
        return out
