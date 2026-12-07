"""Automatic private notes for the companies in `AUTO_DRAFT_COMPANIES` (decision 20).

Every interval: the Open / Pending tickets of those companies created in the last
`AUTO_DRAFT_WINDOW_HOURS` hours, which already carry the automated acknowledgement and have no
agent reply and no AI note, are drafted with the same steps as the Generate button (`desk.py`).
Only a draft without warnings is posted, with the same last check as the Send button. A draft
with warnings is held and a blocked one recorded: both wait on the operator page, where they can
be generated again and sent by hand. Each ticket is drafted once (its first message only); a
failure (Freshdesk, WeKnora, masking) is tried again on the next run.

Everything is held in memory, like the rest of the page (decision 10).
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler

from draft_service.desk import EXPECTED, AlreadyHandledError, Desk, problem
from draft_service.drafting import Blocked
from draft_service.freshdesk import parse_time
from draft_service.tickets import OPEN, PENDING, has_acknowledgement

log = logging.getLogger(__name__)

JOB_ID = "auto-draft"
FIRST_RUN_DELAY = timedelta(minutes=1)  # the masker loads its language model first


class Outcome(StrEnum):
    POSTED = "posted"  # the note is on the ticket
    HELD = "held"  # a draft with warnings: not posted, waits on the page
    BLOCKED = "blocked"  # the draft failed a check: not posted, waits on the page
    FAILED = "failed"  # Freshdesk, WeKnora or masking failed: tried again next run


@dataclass(frozen=True)
class AutoConfig:
    companies: tuple[str, ...] = ()
    interval_minutes: int = 15
    window_hours: int = 24


@dataclass(frozen=True)
class AutoRecord:
    """What automatic drafting did with one ticket. `reason` holds no personal data."""

    ticket_id: int
    outcome: Outcome
    at: datetime
    company: str = ""
    subject: str = ""
    reason: str = ""
    note_id: int | None = None


@dataclass
class RunSummary:
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    counts: Counter[str] = field(default_factory=Counter)
    error: str | None = None  # the run itself failed (e.g. the ticket list could not be read)


class AutoDrafter:
    def __init__(self, desk: Desk, config: AutoConfig) -> None:
        self.desk = desk
        self.config = config
        self.records: dict[int, AutoRecord] = {}
        self.company_ids: dict[str, int] = {}  # configured name -> Freshdesk company ID
        self.missing: list[str] = []  # configured names that match no Freshdesk company
        self.last_run: RunSummary | None = None
        self.scheduler: BackgroundScheduler | None = None
        self._running = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.config.companies)

    @property
    def running(self) -> bool:
        return self._running.locked()

    @property
    def next_run(self) -> datetime | None:
        job = self.scheduler.get_job(JOB_ID) if self.scheduler else None
        return job.next_run_time if job else None

    def attention(self) -> list[AutoRecord]:
        """Held, blocked and failed tickets not sent by hand since, newest first: the to-do list."""
        sent = self.desk.board.sent
        waiting = [
            r
            for r in self.records.values()
            if r.outcome is not Outcome.POSTED and r.ticket_id not in sent
        ]
        return sorted(waiting, key=lambda r: r.at, reverse=True)

    def posted(self) -> list[AutoRecord]:
        done = [r for r in self.records.values() if r.outcome is Outcome.POSTED]
        return sorted(done, key=lambda r: r.at, reverse=True)

    def start_run(self) -> bool:
        """Run once in the background (the Run now button); False when a run is going."""
        if not self.enabled or self.running:
            return False
        self._thread = threading.Thread(target=self.run_once, name="auto-draft", daemon=True)
        self._thread.start()
        return True

    def run_once(self) -> RunSummary | None:
        """One pass over the selected companies; None when another run is going."""
        if not self.enabled or not self._running.acquire(blocking=False):
            return None
        summary = RunSummary(uuid.uuid4().hex[:8], self.desk.services.now())
        try:
            self._run(summary)
        except EXPECTED as exc:
            summary.error = problem(exc)
            log.error("auto run failed", extra={"run_id": summary.run_id, "outcome": "failed"})
        finally:
            summary.finished_at = self.desk.services.now()
            self.last_run = summary
            self._running.release()
        log.info(
            "auto run finished",
            extra={"run_id": summary.run_id, "outcome": "done", **dict(summary.counts)},
        )
        return summary

    def _run(self, summary: RunSummary) -> None:
        self.desk.agent_names()  # learns who the automation agents are
        for ticket in self._candidates():
            outcome = self._handle(ticket, summary.run_id)
            summary.counts[outcome] += 1

    def _company_ids(self) -> list[int]:
        """The IDs of the configured companies; names not found yet are looked up again."""
        unresolved = [n for n in self.config.companies if n not in self.company_ids]
        if unresolved:
            found = self.desk.services.freshdesk.companies_named(unresolved)
            for company in found:
                for name in unresolved:
                    if name.casefold() == company.name.casefold():
                        self.company_ids[name] = company.id
            self.missing = [n for n in self.config.companies if n not in self.company_ids]
            if self.missing:
                log.warning("auto companies not found", extra={"entries": len(self.missing)})
        return list(dict.fromkeys(self.company_ids.values()))

    def _candidates(self) -> list[Mapping[str, Any]]:
        """Open / Pending tickets of the companies, created in the window, not settled yet."""
        since = self.desk.services.now() - timedelta(hours=self.config.window_hours)
        found: dict[int, Mapping[str, Any]] = {}
        for company_id in self._company_ids():
            for ticket in self.desk.services.freshdesk.company_tickets(company_id, since):
                ticket_id = int(ticket["id"])
                if (
                    ticket.get("status") in (OPEN, PENDING)
                    and parse_time(str(ticket["created_at"])) >= since
                    and not self._settled(ticket_id)
                ):
                    found[ticket_id] = ticket
        return sorted(found.values(), key=lambda t: str(t["created_at"]))  # oldest first

    def _settled(self, ticket_id: int) -> bool:
        record = self.records.get(ticket_id)
        settled = record is not None and record.outcome is not Outcome.FAILED
        return settled or ticket_id in self.desk.board.sent

    def _handle(self, ticket: Mapping[str, Any], run_id: str) -> str:
        """Draft one ticket and post it if it is clean; the outcome, or why it was passed by."""
        ticket_id = int(ticket["id"])
        company = self._company_name(ticket)
        subject = str(ticket.get("subject") or "")
        board, freshdesk = self.desk.board, self.desk.services.freshdesk
        with board.lock:
            try:
                if ticket_id in board.sent:
                    return "skipped"
                conversations = freshdesk.conversations(ticket_id)
                if self.desk.taken(ticket_id, conversations):
                    outcome = "skipped"  # an agent replied, or our note is there
                elif not has_acknowledgement(conversations, board.ignored_agents):
                    outcome = "waiting"  # the automated acknowledgement is not there yet
                else:
                    record = self._draft(ticket_id, conversations, company, subject)
                    outcome = record.outcome if record else "skipped"
            except EXPECTED as exc:
                record = self._record(ticket_id, Outcome.FAILED, company, subject, problem(exc))
                outcome = record.outcome
        log.info(
            "auto ticket", extra={"run_id": run_id, "ticket_id": ticket_id, "outcome": outcome}
        )
        return outcome

    def _draft(
        self, ticket_id: int, conversations: list[dict[str, Any]], company: str, subject: str
    ) -> AutoRecord | None:
        result = self.desk.draft(ticket_id, conversations)
        if isinstance(result, Blocked):
            return self._record(ticket_id, Outcome.BLOCKED, company, subject, result.reason)
        if result.warnings:
            reason = " ".join(result.warnings)
            return self._record(ticket_id, Outcome.HELD, company, subject, reason)
        try:
            note_id = self.desk.post(ticket_id, result)
        except AlreadyHandledError:
            return None
        return self._record(ticket_id, Outcome.POSTED, company, subject, note_id=note_id)

    def _record(
        self,
        ticket_id: int,
        outcome: Outcome,
        company: str,
        subject: str,
        reason: str = "",
        note_id: int | None = None,
    ) -> AutoRecord:
        detail = self.desk.board.details.get(ticket_id)
        record = AutoRecord(
            ticket_id,
            outcome,
            self.desk.services.now(),
            company=(detail.company_name if detail else "") or company,
            subject=(detail.subject if detail else "") or subject,
            reason=reason,
            note_id=note_id,
        )
        self.records[ticket_id] = record
        return record

    def _company_name(self, ticket: Mapping[str, Any]) -> str:
        for name, company_id in self.company_ids.items():
            if company_id == ticket.get("company_id"):
                return name
        return ""


def start_scheduler(drafter: AutoDrafter, tz: str) -> BackgroundScheduler | None:
    """Run `drafter` every interval, first a minute after start; None when it is off."""
    if not drafter.enabled:
        return None
    scheduler = BackgroundScheduler(timezone=tz)
    scheduler.add_job(
        drafter.run_once,
        "interval",
        minutes=drafter.config.interval_minutes,
        id=JOB_ID,
        max_instances=1,
        coalesce=True,
        next_run_time=drafter.desk.services.now() + FIRST_RUN_DELAY,
    )
    scheduler.start()
    drafter.scheduler = scheduler
    log.info(
        "auto drafting started",
        extra={
            "companies": len(drafter.config.companies),
            "interval_minutes": drafter.config.interval_minutes,
        },
    )
    return scheduler
