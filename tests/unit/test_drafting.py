from __future__ import annotations

import logging
import re

import pytest

from draft_service.drafting import Blocked, Draft, draft_reply, known_values
from draft_service.tickets import TicketView, to_view
from draft_service.weknora import WeKnoraError
from kb_core.masking.masker import PiiMasker
from tests.support.fake_freshdesk import ticket
from tests.support.fake_weknora import FakeAgent

AGENTS = ["Kasun Fernando"]
PLANTED = ["Nimal", "Perera", "0771234567", "077 123 4567", "acme-lanka.example", "Acme Lanka"]


def view(**changes: object) -> TicketView:
    return to_view(ticket(10231, **changes))  # type: ignore[arg-type]


def test_known_values_hold_the_client_the_company_and_the_agents() -> None:
    known = known_values(view(), AGENTS)
    assert known.people == ("Nimal Perera", "Kasun Fernando")
    assert known.emails == ("nimal.perera@acme-lanka.example",)
    assert known.phones == ("0771234567",)
    assert known.companies == ("Acme Lanka (Pvt) Ltd",)


def test_nothing_personal_reaches_weknora_and_the_draft_gets_the_names_back(
    masker: PiiMasker,
) -> None:
    def reply(query: str) -> str:
        person = re.search(r"<PERSON_\d+>", query)
        assert person is not None
        return f"{person.group()} can apply it from Leave Entry."

    agent = FakeAgent(reply)
    conversations = [
        {
            "private": False,
            "incoming": True,
            "body_text": "Any update? Mail me at nimal.perera@acme-lanka.example",
            "created_at": "2026-11-11T04:00:00Z",
        },
        {"private": True, "incoming": False, "body_text": "Kasun Fernando: escalate, VIP client"},
    ]

    result = draft_reply(view(), conversations, AGENTS, agent, masker)

    sent = agent.queries[0]
    for value in PLANTED:
        assert value.casefold() not in sent.casefold()
    assert "escalate" not in sent  # the private note is never sent (hard rule 3)
    assert sent.startswith("Subject:Cannot apply annual leave.Description:<PERSON_1> cannot apply")
    assert ".Client follow-up:Any update? Mail me at <EMAIL_1>" in sent
    assert ".." not in sent
    assert isinstance(result, Draft)
    assert result.text == "Nimal Perera can apply it from Leave Entry."
    assert result.warnings == ()
    assert agent.created == [10231] and agent.deleted == ["session-10231-1"]


def test_reply_that_repeats_a_masked_value_is_blocked(masker: PiiMasker) -> None:
    agent = FakeAgent("Please ask Nimal Perera to call 077 123 4567.")
    result = draft_reply(view(), [], AGENTS, agent, masker)
    assert isinstance(result, Blocked)
    assert "personal data" in result.reason
    assert "Nimal" not in result.reason and "077" not in result.reason
    assert agent.deleted == ["session-10231-1"]


@pytest.mark.parametrize("reply", ["Ask <PERSON_9> to retry.", "Ask [PERSON_1] to retry."])
def test_reply_with_a_stray_placeholder_is_blocked(masker: PiiMasker, reply: str) -> None:
    result = draft_reply(view(), [], AGENTS, FakeAgent(reply), masker)
    assert isinstance(result, Blocked) and "placeholder" in result.reason


@pytest.mark.parametrize("reply", ["", "   \n", "Hi,\n\nBest regards,\nSupport"])
def test_empty_reply_is_blocked(masker: PiiMasker, reply: str) -> None:
    result = draft_reply(view(), [], AGENTS, FakeAgent(reply), masker)
    assert isinstance(result, Blocked) and "empty" in result.reason


def test_made_up_example_value_is_a_warning_not_a_block(masker: PiiMasker) -> None:
    agent = FakeAgent("Enter the number in full, for example 0112 555 019, then save.")
    result = draft_reply(view(), [], AGENTS, agent, masker)
    assert isinstance(result, Draft)
    assert len(result.warnings) == 1 and "PHONE" in result.warnings[0]
    assert "0112 555 019" in result.text


def test_session_is_deleted_when_the_agent_fails(masker: PiiMasker) -> None:
    agent = FakeAgent()
    agent.fail_reply = True
    with pytest.raises(WeKnoraError):
        draft_reply(view(), [], AGENTS, agent, masker)
    assert agent.deleted == ["session-10231-1"]


def test_session_that_cannot_be_deleted_is_a_warning(
    masker: PiiMasker, caplog: pytest.LogCaptureFixture
) -> None:
    agent = FakeAgent()
    agent.fail_delete = True
    with caplog.at_level(logging.ERROR, logger="draft_service.drafting"):
        result = draft_reply(view(), [], AGENTS, agent, masker)
    assert isinstance(result, Draft)
    assert any("WeKnora session" in warning for warning in result.warnings)
    record = caplog.records[0]
    assert (record.__dict__["ticket_id"], record.__dict__["outcome"]) == (10231, "session_left")


def test_log_lines_hold_no_ticket_text(masker: PiiMasker, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        draft_reply(view(), [], AGENTS, FakeAgent(), masker)
    logged = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    for value in PLANTED:
        assert value not in logged


def test_truncated_reply_is_a_draft_with_a_warning(masker: PiiMasker) -> None:
    agent = FakeAgent("Open Leave Entry and")
    agent.truncated = True
    result = draft_reply(view(), [], AGENTS, agent, masker)
    assert isinstance(result, Draft) and result.text == "Open Leave Entry and"
    assert len(result.warnings) == 1 and "cut short" in result.warnings[0]
