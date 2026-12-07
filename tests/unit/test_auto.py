"""Automatic private notes for selected companies (decision 20), against fakes only."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from draft_service.auto import (
    FIRST_RUN_DELAY,
    JOB_ID,
    AutoConfig,
    AutoDrafter,
    Outcome,
    start_scheduler,
)
from draft_service.cli import auto_config
from draft_service.drafting import Blocked, Draft
from draft_service.web import Services, create_app
from kb_core.config import Settings
from kb_core.masking.masker import PiiMasker
from tests.support.fake_freshdesk import FakeFreshdesk, ticket
from tests.support.fake_weknora import FakeAgent

NOW = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)
ACME = "Acme Lanka (Pvt) Ltd"  # the fake ticket's default company, ID 501
BETA = (502, "Beta Holdings PLC")
RECENT = "2026-11-13T05:00:00Z"  # an hour before NOW
OLD = "2026-11-11T05:00:00Z"  # outside the 24-hour window
CLEAN = "Hello,\n\nPlease open **Leave Entry** and retry.\n\nRegards,\nBot"


class Auto:
    """Automatic drafting under test, with its fakes."""

    def __init__(
        self,
        masker: PiiMasker,
        tickets: list[dict[str, Any]],
        agent: FakeAgent | None = None,
        companies: tuple[str, ...] = (ACME,),
        now: Callable[[], datetime] = lambda: NOW,
    ) -> None:
        self.freshdesk = FakeFreshdesk(tickets)
        self.agent = agent or FakeAgent(CLEAN)
        services = Services(
            freshdesk=self.freshdesk.client(),
            agent=self.agent,
            masker=lambda: masker,
            automation_agents=("auto@support.example",),
            now=now,
        )
        self.app = create_app(services, AutoConfig(companies))
        self.drafter: AutoDrafter = self.app.state.auto
        self.board = self.app.state.board

    def outcome(self, ticket_id: int) -> Outcome:
        return self.drafter.records[ticket_id].outcome


@pytest.fixture
def auto(masker: PiiMasker, clean_env: None) -> Auto:
    one = Auto(masker, [ticket(1, created_at=RECENT)])
    one.freshdesk.acknowledge(1)
    return one


def test_a_clean_draft_is_posted_as_a_private_note(auto: Auto) -> None:
    summary = auto.drafter.run_once()
    assert summary is not None and summary.counts == {"posted": 1}
    assert [(tid, body["private"]) for tid, body in auto.freshdesk.notes] == [(1, True)]
    body = auto.freshdesk.notes[0][1]["body"]  # the same note as the Send button posts
    assert body == "<p>Hi,</p><p>Please open <b>Leave Entry</b> and retry.</p><p>AI Assistant</p>"
    assert auto.outcome(1) is Outcome.POSTED and auto.board.sent == {1: 7001}
    assert auto.drafter.records[1].company == ACME
    assert auto.agent.deleted == ["session-1-1"]  # the WeKnora session is gone


def test_the_only_write_is_a_private_note(auto: Auto) -> None:
    auto.drafter.run_once()
    writes = auto.freshdesk.writes()
    assert [(w.method, w.url.path) for w in writes] == [("POST", "/api/v2/tickets/1/notes")]


def test_weknora_gets_the_masked_ticket_only(auto: Auto) -> None:
    auto.drafter.run_once()
    (query,) = auto.agent.queries
    for value in ("Nimal", "Perera", "077 123 4567"):
        assert value not in query


def test_a_ticket_waits_for_the_automated_acknowledgement(
    masker: PiiMasker, clean_env: None
) -> None:
    auto = Auto(masker, [ticket(1, created_at=RECENT)])
    summary = auto.drafter.run_once()
    assert summary is not None and summary.counts == {"waiting": 1}
    assert auto.agent.created == [] and auto.drafter.records == {}
    auto.freshdesk.acknowledge(1)
    auto.drafter.run_once()
    assert auto.outcome(1) is Outcome.POSTED


def test_a_draft_with_warnings_is_held_not_posted(auto: Auto) -> None:
    auto.agent.truncated = True
    auto.drafter.run_once()
    assert auto.outcome(1) is Outcome.HELD and "cut short" in auto.drafter.records[1].reason
    assert auto.freshdesk.notes == []
    assert isinstance(auto.board.results[1], Draft)  # waits on the page, ready to send by hand
    assert [r.ticket_id for r in auto.drafter.attention()] == [1]


def test_a_blocked_draft_is_recorded_not_posted(masker: PiiMasker, clean_env: None) -> None:
    auto = Auto(masker, [ticket(1, created_at=RECENT)], agent=FakeAgent(""))
    auto.freshdesk.acknowledge(1)
    auto.drafter.run_once()
    assert auto.outcome(1) is Outcome.BLOCKED and "empty reply" in auto.drafter.records[1].reason
    assert auto.freshdesk.notes == [] and isinstance(auto.board.results[1], Blocked)


def test_a_ticket_is_drafted_once(auto: Auto) -> None:
    auto.agent.truncated = True
    auto.drafter.run_once()
    auto.agent.truncated = False
    auto.freshdesk.conversations[1].append(  # the client writes again
        {"private": False, "incoming": True, "user_id": 9001, "body_text": "Any news?"}
    )
    summary = auto.drafter.run_once()
    assert summary is not None and summary.counts == {}
    assert auto.agent.created == [1] and auto.freshdesk.notes == []


@pytest.mark.parametrize(
    "conversation",
    [
        {"private": False, "incoming": False, "user_id": 1, "body_text": "Please retry."},
        {
            "private": True,
            "incoming": False,
            "user_id": 1,
            "body_text": "Hi,\nOpen it.\nAI Assistant",
        },
    ],
    ids=["an agent replied", "our note is there"],
)
def test_an_answered_or_noted_ticket_is_passed_by(auto: Auto, conversation: dict[str, Any]) -> None:
    auto.freshdesk.conversations[1].append(conversation)
    summary = auto.drafter.run_once()
    assert summary is not None and summary.counts == {"skipped": 1}
    assert auto.agent.created == [] and auto.freshdesk.notes == []


def test_only_new_tickets_of_the_selected_companies(masker: PiiMasker, clean_env: None) -> None:
    auto = Auto(
        masker,
        [
            ticket(1, created_at=OLD),  # the backlog stays manual
            ticket(2, created_at=RECENT, company=BETA),  # not a selected company
            ticket(3, created_at=RECENT, status=4),  # resolved
            ticket(4, created_at=RECENT),
        ],
    )
    auto.freshdesk.acknowledge(1, 2, 3, 4)
    auto.drafter.run_once()
    assert auto.agent.created == [4] and list(auto.drafter.records) == [4]


def test_a_failure_is_tried_again_next_run(auto: Auto) -> None:
    auto.agent.fail_reply = True
    auto.drafter.run_once()
    assert auto.outcome(1) is Outcome.FAILED and "WeKnora" in auto.drafter.records[1].reason
    auto.agent.fail_reply = False
    auto.drafter.run_once()
    assert auto.outcome(1) is Outcome.POSTED and auto.drafter.attention() == []


def test_a_failed_note_is_tried_again_next_run(auto: Auto) -> None:
    auto.freshdesk.fail_notes = True
    auto.drafter.run_once()
    assert auto.outcome(1) is Outcome.FAILED and 1 not in auto.board.sent
    auto.freshdesk.fail_notes = False
    auto.drafter.run_once()
    assert auto.outcome(1) is Outcome.POSTED and len(auto.freshdesk.notes) == 1


def test_a_run_that_cannot_read_freshdesk_reports_it(auto: Auto) -> None:
    auto.freshdesk.fail_list = True
    summary = auto.drafter.run_once()
    assert summary is not None and summary.error and "Freshdesk" in summary.error
    assert auto.drafter.last_run is summary


def test_company_names_that_match_nothing_are_reported(masker: PiiMasker, clean_env: None) -> None:
    auto = Auto(
        masker, [ticket(1, created_at=RECENT)], companies=("acme lanka (pvt) ltd", "Nobody")
    )
    auto.freshdesk.acknowledge(1)
    auto.drafter.run_once()
    assert auto.drafter.company_ids == {"acme lanka (pvt) ltd": 501}
    assert auto.drafter.missing == ["Nobody"] and auto.outcome(1) is Outcome.POSTED


def test_off_without_companies(masker: PiiMasker, clean_env: None) -> None:
    auto = Auto(masker, [ticket(1, created_at=RECENT)], companies=())
    assert not auto.drafter.enabled
    assert auto.drafter.run_once() is None and not auto.drafter.start_run()
    assert start_scheduler(auto.drafter, "Asia/Colombo") is None
    assert auto.freshdesk.requests == []


def test_run_now_runs_in_the_background(auto: Auto) -> None:
    assert auto.drafter.start_run()
    assert auto.drafter._thread is not None
    auto.drafter._thread.join(timeout=30)
    assert auto.outcome(1) is Outcome.POSTED


def test_the_scheduler_runs_every_interval_first_after_a_minute(
    masker: PiiMasker, clean_env: None
) -> None:
    now = datetime.now(UTC)
    auto = Auto(masker, [], now=lambda: now)
    scheduler = start_scheduler(auto.drafter, "Asia/Colombo")
    assert scheduler is not None
    try:
        job = scheduler.get_job(JOB_ID)
        assert job.trigger.interval == timedelta(minutes=15)
        assert job.max_instances == 1 and job.coalesce
        assert auto.drafter.next_run == now + FIRST_RUN_DELAY
    finally:
        scheduler.shutdown(wait=False)


def test_auto_config_comes_from_the_settings(
    clean_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTO_DRAFT_COMPANIES", f"{ACME}, Beta Holdings PLC")
    monkeypatch.setenv("AUTO_DRAFT_INTERVAL_MINUTES", "30")
    settings = Settings(_env_file=None, database_url="postgresql://x")  # type: ignore[call-arg]
    assert auto_config(settings) == AutoConfig((ACME, "Beta Holdings PLC"), 30, 24)


def page(auto: Auto) -> TestClient:
    return TestClient(auto.app, base_url="http://127.0.0.1:8000")


def test_the_page_says_when_automatic_drafting_is_off(masker: PiiMasker, clean_env: None) -> None:
    auto = Auto(masker, [ticket(1, created_at=RECENT)], companies=())
    html = page(auto).get("/").text
    assert "Automatic drafting" in html and "Set AUTO_DRAFT_COMPANIES" in html
    assert "/auto/run" not in html


def test_a_held_ticket_waits_on_the_page_and_can_be_sent_by_hand(auto: Auto) -> None:
    auto.agent.truncated = True
    auto.drafter.run_once()
    http = page(auto)
    html = http.get("/").text
    assert "Needs attention (1)" in html and 'href="/tickets/1"' in html and "Held" in html
    assert "1 held" in html and ACME in html
    ticket_page = http.get("/tickets/1").text
    assert "Held by automatic drafting" in ticket_page and "Send as private note" in ticket_page

    auto.agent.truncated = False  # generate again: a clean draft this time
    token = auto.board.token
    assert http.post("/tickets/1/draft", data={"token": token}).status_code == 200
    http.post("/tickets/1/send", data={"token": token})
    assert [tid for tid, _ in auto.freshdesk.notes] == [1]
    assert auto.drafter.attention() == []
    assert "Held by automatic drafting" not in http.get("/tickets/1").text
    assert "Needs attention" not in http.get("/").text


def test_a_posted_ticket_says_so_on_its_page(auto: Auto) -> None:
    auto.drafter.run_once()
    html = page(auto).get("/tickets/1").text
    assert "Sent as private note 7001 automatically" in html


def test_run_now_needs_the_form_token(auto: Auto) -> None:
    http = page(auto)
    assert http.post("/auto/run", data={"token": "wrong"}).status_code == 403
    assert auto.drafter.records == {}
    response = http.post("/auto/run", data={"token": auto.board.token}, follow_redirects=False)
    assert response.status_code == 303
    assert auto.drafter._thread is not None
    auto.drafter._thread.join(timeout=30)
    assert auto.outcome(1) is Outcome.POSTED


def test_the_page_warns_about_names_and_missing_automation_agents(
    masker: PiiMasker, clean_env: None
) -> None:
    auto = Auto(masker, [ticket(1, created_at=RECENT)], companies=(ACME, "Nobody Ltd"))
    auto.drafter.run_once()
    html = page(auto).get("/").text
    assert "match no Freshdesk company" in html and "Nobody Ltd" in html

    services = auto.app.state.desk.services
    services.automation_agents = ()
    assert "FRESHDESK_AUTOMATION_AGENTS is empty" in page(auto).get("/").text
