from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from draft_service.web import Services, company_options, create_app, of_company
from kb_core.masking.masker import PiiMasker
from tests.support.fake_freshdesk import FakeFreshdesk, ticket
from tests.support.fake_weknora import FakeAgent

NOW = datetime(2026, 11, 13, 6, 0, tzinfo=UTC)
BETA = (502, "Beta Holdings PLC")


class Page:
    """The page under test with its fakes."""

    def __init__(
        self,
        masker: PiiMasker,
        tickets: list[dict[str, Any]] | None = None,
        agent: FakeAgent | None = None,
        automation_agents: tuple[str, ...] = (),
    ) -> None:
        default = [
            ticket(1, created_at="2026-11-10T04:00:00Z"),
            ticket(2, company=BETA, requester="Saman Silva", subject="Payslip is blank"),
            ticket(3, company=None, subject="Login help"),
            ticket(4, responded=True, subject="Already answered"),
        ]
        self.freshdesk = FakeFreshdesk(tickets if tickets is not None else default)
        self.agent = agent or FakeAgent(
            "Hello,\n\nPlease open **Leave Entry** and retry.\n\nRegards,\nBot"
        )
        services = Services(
            freshdesk=self.freshdesk.client(),
            agent=self.agent,
            masker=lambda: masker,
            lookback_days=30,
            automation_agents=automation_agents,
            now=lambda: NOW,
        )
        self.app = create_app(services)
        self.http = TestClient(self.app, base_url="http://127.0.0.1:8000")
        self.token = self.app.state.board.token

    def post(self, path: str, token: str | None = None) -> httpx.Response:
        return self.http.post(path, data={"token": self.token if token is None else token})


@pytest.fixture
def page(masker: PiiMasker, clean_env: None) -> Page:
    return Page(masker)


def test_list_shows_only_waiting_tickets(page: Page) -> None:
    response = page.http.get("/")
    assert response.status_code == 200
    for expected in ("#1", "#2", "#3", "Payslip is blank", "Saman Silva", "Beta Holdings PLC"):
        assert expected in response.text
    assert "Already answered" not in response.text
    assert "All companies (3)" in response.text
    assert "Loaded 2026-11-13 11:30 (+0530)" in response.text  # 06:00 UTC in Colombo
    since = page.freshdesk.requests[0].url.params["updated_since"]
    assert since == "2026-10-14T06:00:00Z"  # 30 days back


def test_company_filter(page: Page) -> None:
    response = page.http.get("/", params={"company": "502"})
    assert "Payslip is blank" in response.text
    assert "Cannot apply annual leave" not in response.text and "Login help" not in response.text
    assert "1 of 3 shown" in response.text

    without = page.http.get("/", params={"company": "none"})
    assert "Login help" in without.text and "Payslip is blank" not in without.text


def test_company_options_and_filter_helpers(page: Page) -> None:
    page.http.get("/")
    tickets = list(page.app.state.board.tickets.values())
    options = company_options(tickets)
    assert [(o.value, o.name) for o in options] == [
        ("501", "Acme Lanka (Pvt) Ltd"),
        ("502", "Beta Holdings PLC"),
        ("none", "(No company)"),
    ]
    assert [t.id for t in of_company(tickets, "501")] == [1]
    assert len(of_company(tickets, "")) == 3 and of_company(tickets, "999") == []


def test_list_is_loaded_once_until_refresh(page: Page) -> None:
    page.http.get("/")
    page.http.get("/")
    listing = [r for r in page.freshdesk.requests if r.url.path == "/api/v2/tickets"]
    assert len(listing) == 1

    page.freshdesk.tickets[5] = ticket(5, subject="New since the first load")
    assert "New since the first load" in page.post("/refresh").text


def test_ticket_details(page: Page) -> None:
    page.http.get("/")
    response = page.http.get("/tickets/1")
    assert response.status_code == 200
    for expected in (
        "Ticket #1",
        "Cannot apply annual leave",
        "Nimal Perera cannot apply leave. Call 077 123 4567.",
        "Acme Lanka (Pvt) Ltd",
        ">Generate<",
    ):
        assert expected in response.text
    assert "Send as private note" not in response.text  # nothing to send yet


def test_ticket_outside_the_list_is_not_found(page: Page) -> None:
    page.http.get("/")
    assert page.http.get("/tickets/4").status_code == 404  # already answered: not loaded
    assert page.post("/tickets/4/draft").status_code == 404
    assert page.agent.queries == []


def test_draft_then_send(page: Page) -> None:
    page.http.get("/")
    drafted = page.post("/tickets/1/draft")
    assert "Please open **Leave Entry** and retry." in drafted.text
    assert "Send as private note" in drafted.text
    assert page.freshdesk.notes == []  # drafting posts nothing
    assert "Nimal" not in page.agent.queries[0] and page.agent.deleted == ["session-1-1"]
    assert "Reply ready" in page.http.get("/").text

    sent = page.post("/tickets/1/send")
    assert "Sent as private note 7001" in sent.text
    assert page.freshdesk.notes == [
        (
            1,
            {
                "body": "<p>Hi,</p><p>Please open <b>Leave Entry</b> and retry.</p>"
                "<p>AI Assistant</p>",
                "private": True,
            },
        )
    ]
    assert "#1</a>" not in page.http.get("/").text  # it left the list
    writes = page.freshdesk.writes()
    assert [(w.method, w.url.path) for w in writes] == [("POST", "/api/v2/tickets/1/notes")]


def test_send_twice_posts_once(page: Page) -> None:
    page.http.get("/")
    page.post("/tickets/1/draft")
    page.post("/tickets/1/send")
    again = page.post("/tickets/1/send")
    assert again.status_code == 200 and len(page.freshdesk.notes) == 1


def test_sent_ticket_stays_out_after_refresh_and_keeps_its_page(page: Page) -> None:
    page.http.get("/")
    page.post("/tickets/1/draft")
    page.post("/tickets/1/send")
    refreshed = page.post("/refresh")
    assert "#1</a>" not in refreshed.text
    assert "Sent as private note 7001" in page.http.get("/tickets/1").text


def test_send_without_a_draft_posts_nothing(page: Page) -> None:
    page.http.get("/")
    page.post("/tickets/1/send")
    assert page.freshdesk.notes == []


def test_text_from_the_browser_is_never_posted(page: Page) -> None:
    page.http.get("/")
    page.post("/tickets/1/draft")
    data = {"token": page.token, "body": "Text typed by someone", "note": "x"}
    page.http.post("/tickets/1/send", data=data)
    assert "Text typed by someone" not in page.freshdesk.notes[0][1]["body"]


def test_blocked_draft_cannot_be_sent(masker: PiiMasker, clean_env: None) -> None:
    page = Page(masker, agent=FakeAgent("Please ask Nimal Perera to call 077 123 4567."))
    page.http.get("/")

    drafted = page.post("/tickets/1/draft")
    assert "Not sendable" in drafted.text
    assert "Send as private note" not in drafted.text
    assert "077 123 4567" not in drafted.text.split("AI reply")[1]  # the reply is not shown
    page.post("/tickets/1/send")
    assert page.freshdesk.notes == []


def test_agent_reply_since_loading_stops_the_draft(page: Page) -> None:
    page.http.get("/")
    page.freshdesk.conversations[1] = [{"private": False, "incoming": False, "body_text": "Done."}]
    response = page.post("/tickets/1/draft")
    assert "An agent has already replied" in response.text
    assert page.agent.queries == []
    assert "#1</a>" not in page.http.get("/").text


def test_ai_note_added_since_drafting_stops_the_send(page: Page) -> None:
    page.http.get("/")
    page.post("/tickets/1/draft")
    page.freshdesk.conversations[1] = [
        {"private": True, "incoming": False, "body_text": "Hi,\n\nTry again.\n\nAI Assistant"}
    ]
    response = page.post("/tickets/1/send")
    assert "already has an AI Assistant note" in response.text
    assert page.freshdesk.notes == []


def test_weknora_failure_is_shown_and_nothing_is_stored(page: Page) -> None:
    page.http.get("/")
    page.agent.fail_reply = True
    response = page.post("/tickets/1/draft")
    assert "WeKnora could not draft a reply" in response.text
    assert "Send as private note" not in response.text
    assert page.agent.deleted == ["session-1-1"]


def test_failed_note_keeps_the_draft_and_warns(page: Page) -> None:
    page.http.get("/")
    page.post("/tickets/1/draft")
    page.freshdesk.fail_notes = True
    response = page.post("/tickets/1/send")
    assert "Check the ticket in Freshdesk before sending again" in response.text
    assert "Send as private note" in response.text


@pytest.mark.parametrize("path", ["/refresh", "/tickets/1/draft", "/tickets/1/send"])
def test_post_without_the_page_token_is_refused(page: Page, path: str) -> None:
    page.http.get("/")
    page.post("/tickets/1/draft")
    before = len(page.agent.queries)
    assert page.post(path, token="wrong").status_code == 403
    assert page.http.post(path).status_code == 403
    assert len(page.agent.queries) == before and page.freshdesk.notes == []


def test_other_host_names_are_refused(page: Page) -> None:
    response = page.http.get("/", headers={"host": "evil.example"})
    assert response.status_code == 400
    assert page.freshdesk.requests == []


def test_ticket_text_is_escaped_in_the_page(masker: PiiMasker, clean_env: None) -> None:
    page = Page(masker, [ticket(1, subject="<script>alert(1)</script>")])
    assert "<script>alert(1)</script>" not in page.http.get("/").text
    assert "&lt;script&gt;" in page.http.get("/tickets/1").text


def test_freshdesk_failure_on_load_is_shown_and_retried(page: Page) -> None:
    page.freshdesk.fail_list = True
    response = page.http.get("/")
    assert response.status_code == 200
    assert "Freshdesk could not be reached" in response.text and "status 401" in response.text

    page.freshdesk.fail_list = False
    assert "Payslip is blank" in page.http.get("/").text


def test_serve_reports_a_missing_setting(clean_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from draft_service import cli
    from kb_core.config import get_settings

    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setattr(cli, "configure_logging", lambda level: None)  # keep the root logger
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(cli.app, ["serve"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 1
    assert "FRESHDESK_DOMAIN is not set" in result.output


AUTO_REPLY = {"private": False, "incoming": False, "user_id": 77, "body_text": "We got it."}


def test_ticket_answered_only_by_an_automation_agent_is_listed_and_drafted(
    masker: PiiMasker, clean_env: None
) -> None:
    page = Page(masker, automation_agents=("auto@support.example",))
    page.freshdesk.conversations[4] = [AUTO_REPLY]  # ticket 4 has a response time

    assert "Already answered" in page.http.get("/").text
    drafted = page.post("/tickets/4/draft")
    assert "Send as private note" in drafted.text
    assert "We got it" not in page.agent.queries[0]  # the automated reply is not sent to WeKnora
    assert "Sent as private note" in page.post("/tickets/4/send").text


def test_human_reply_after_the_automated_one_stops_the_draft(
    masker: PiiMasker, clean_env: None
) -> None:
    page = Page(masker, automation_agents=("77",))
    page.freshdesk.conversations[4] = [AUTO_REPLY]
    page.http.get("/")
    page.freshdesk.conversations[4].append({**AUTO_REPLY, "user_id": 1, "body_text": "Fixed."})

    assert "An agent has already replied" in page.post("/tickets/4/draft").text
    assert page.agent.queries == []


def test_unknown_automation_agent_is_shown_on_the_page(masker: PiiMasker, clean_env: None) -> None:
    page = Page(masker, automation_agents=("typo@support.example",))
    text = page.http.get("/").text
    assert "match no Freshdesk agent" in text and "typo@support.example" in text
    assert "Already answered" not in text


def test_list_and_details_never_call_weknora(page: Page) -> None:
    page.http.get("/")
    page.http.get("/tickets/1")
    page.http.get("/tickets/2")
    assert page.agent.created == [] and page.agent.queries == []  # only Generate calls WeKnora
    assert page.freshdesk.writes() == []


def test_kind_and_confidence_are_shown_but_not_posted(masker: PiiMasker, clean_env: None) -> None:
    agent = FakeAgent("kind: incident\nconfidence: check\nreply: Please open Leave Entry.")
    page = Page(masker, agent=agent)
    page.http.get("/")

    drafted = page.post("/tickets/1/draft").text
    assert "Kind: <strong>incident</strong>" in drafted
    assert "Confidence: <strong>check</strong>" in drafted
    page.post("/tickets/1/send")
    body = page.freshdesk.notes[0][1]["body"]
    assert body == "<p>Hi,</p><p>Please open Leave Entry.</p><p>AI Assistant</p>"
