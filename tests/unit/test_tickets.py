from __future__ import annotations

from datetime import UTC, datetime

from draft_service.tickets import (
    automation_agent_ids,
    client_messages,
    has_acknowledgement,
    has_agent_reply,
    has_ai_note,
    is_waiting,
    load_ticket,
    load_waiting,
)
from tests.support.fake_freshdesk import FakeFreshdesk, ticket

SINCE = datetime(2026, 10, 14, tzinfo=UTC)


def test_load_waiting_keeps_open_and_pending_without_an_agent_reply(clean_env: None) -> None:
    fake = FakeFreshdesk(
        [
            ticket(1, status=2, created_at="2026-11-10T04:00:00Z"),
            ticket(2, status=3, created_at="2026-11-11T04:00:00Z"),
            ticket(3, status=2, responded=True),
            ticket(4, status=4),  # resolved
            ticket(5, status=5),  # closed
        ]
    )
    views = load_waiting(fake.client(), SINCE)

    assert [v.id for v in views] == [2, 1]  # newest first
    request = fake.requests[0]
    assert request.url.params["updated_since"] == "2026-10-14T00:00:00Z"
    assert request.url.params["include"] == "stats,requester,company"
    assert fake.writes() == []


def test_list_view_has_client_and_company_but_no_description(clean_env: None) -> None:
    view = load_waiting(FakeFreshdesk([ticket(1)]).client(), SINCE)[0]
    assert (view.id, view.subject) == (1, "Cannot apply annual leave")
    assert (view.client_name, view.company_id) == ("Nimal Perera", 501)
    assert view.company_name == "Acme Lanka (Pvt) Ltd"
    assert view.description == "" and view.status_name == "Open"


def test_ticket_without_a_company(clean_env: None) -> None:
    view = load_waiting(FakeFreshdesk([ticket(1, company=None)]).client(), SINCE)[0]
    assert view.company_id is None and view.company_name == ""


def test_load_waiting_reads_names_by_id_when_the_combined_include_is_refused(
    clean_env: None,
) -> None:
    fake = FakeFreshdesk([ticket(1), ticket(2), ticket(3, responded=True)])
    fake.refuse_combined_include = True

    views = load_waiting(fake.client(), SINCE)

    assert sorted(v.id for v in views) == [1, 2]
    assert {v.client_name for v in views} == {"Nimal Perera"}
    assert {v.company_name for v in views} == {"Acme Lanka (Pvt) Ltd"}
    paths = [r.url.path for r in fake.requests]
    assert paths.count("/api/v2/companies/501") == 1  # one company, read once
    assert "/api/v2/contacts/9003" not in paths  # the answered ticket is not looked up
    assert fake.writes() == []


def test_load_ticket_has_the_description(clean_env: None) -> None:
    fake = FakeFreshdesk([ticket(7)])
    view = load_ticket(fake.client(), 7)
    assert view.description.startswith("Nimal Perera cannot apply leave")
    assert (view.client_email, view.client_phone) == (
        "nimal.perera@acme-lanka.example",
        "0771234567",
    )
    assert fake.requests[0].url.params["include"] == "stats,requester,company"


def test_is_waiting_uses_either_response_time() -> None:
    assert is_waiting({"status": 2, "stats": {}})
    assert is_waiting({"status": 3})
    assert not is_waiting({"status": 2, "stats": {"agent_responded_at": "2026-11-10T06:00:00Z"}})
    assert not is_waiting({"status": 2, "stats": {"first_responded_at": "2026-11-10T06:00:00Z"}})


def test_has_agent_reply() -> None:
    client_reply = {"private": False, "incoming": True, "body_text": "any update?"}
    note = {"private": True, "incoming": False, "body_text": "internal"}
    agent_reply = {"private": False, "incoming": False, "body_text": "Please try again."}
    assert not has_agent_reply([client_reply, note])
    assert has_agent_reply([client_reply, agent_reply])


def test_has_ai_note() -> None:
    ours = {"private": True, "body_text": "Hi,\n\nPlease open Leave Entry.\n\nAI Assistant \n"}
    other = {"private": True, "body_text": "Asked the AI Assistant team to check."}
    public = {"private": False, "body_text": "Hi,\n\nDone.\n\nAI Assistant"}
    assert has_ai_note([other, ours])
    assert not has_ai_note([other, public])


def test_client_messages_are_public_incoming_only_in_time_order() -> None:
    conversations = [
        {"private": False, "incoming": True, "body_text": "second", "created_at": "2026-11-12"},
        {
            "private": True,
            "incoming": False,
            "body_text": "private note",
            "created_at": "2026-11-11",
        },
        {"private": False, "incoming": True, "body_text": "first", "created_at": "2026-11-10"},
        {
            "private": False,
            "incoming": False,
            "body_text": "agent reply",
            "created_at": "2026-11-09",
        },
        {"private": False, "incoming": True, "body_text": "  ", "created_at": "2026-11-13"},
    ]
    assert client_messages(conversations) == ["first", "second"]


AUTO = frozenset({77})


def reply(user_id: int, text: str = "We received your request.") -> dict[str, object]:
    return {"private": False, "incoming": False, "user_id": user_id, "body_text": text}


def test_automation_agent_ids_by_email_and_by_id() -> None:
    agents = FakeFreshdesk().agents
    ids, unknown = automation_agent_ids(["auto@SUPPORT.example", "905", "nobody@x.example"], agents)
    assert ids == {77, 905}  # an ID is used even when it is not in the agent list
    assert unknown == ["nobody@x.example"]
    assert automation_agent_ids([], agents) == (frozenset(), [])


def test_reply_of_an_automation_agent_is_not_an_agent_reply() -> None:
    assert has_agent_reply([reply(77)])  # nothing configured: any agent's reply counts
    assert not has_agent_reply([reply(77)], AUTO)
    assert has_agent_reply([reply(77), reply(1, "Please try again.")], AUTO)


def test_has_acknowledgement_is_a_public_reply_of_an_automation_agent() -> None:
    client = {"private": False, "incoming": True, "user_id": 77, "body_text": "Hi"}
    note = {"private": True, "incoming": False, "user_id": 77, "body_text": "Due date set"}
    assert has_acknowledgement([reply(77)], AUTO)
    assert not has_acknowledgement([reply(1)], AUTO)  # a human agent's reply
    assert not has_acknowledgement([client, note], AUTO)
    assert not has_acknowledgement([reply(77)], frozenset())  # no automation agents configured


def test_load_waiting_keeps_tickets_answered_only_by_automation(clean_env: None) -> None:
    fake = FakeFreshdesk(
        [
            ticket(1),  # no reply at all
            ticket(2, responded=True),  # only the automation replied
            ticket(3, responded=True),  # a human replied after the automation
            ticket(4, responded=True, status=5),  # closed: never checked
        ]
    )
    fake.conversations[2] = [reply(77)]
    fake.conversations[3] = [reply(77), reply(1, "Please try again.")]

    views = load_waiting(fake.client(), SINCE, AUTO)

    assert sorted(v.id for v in views) == [1, 2]
    checked = [r.url.path for r in fake.requests if r.url.path.endswith("/conversations")]
    assert sorted(checked) == [
        "/api/v2/tickets/2/conversations",
        "/api/v2/tickets/3/conversations",
    ]
    assert fake.writes() == []


def test_load_waiting_without_automation_agents_reads_no_conversations(clean_env: None) -> None:
    fake = FakeFreshdesk([ticket(1), ticket(2, responded=True)])
    fake.conversations[2] = [reply(77)]
    assert [v.id for v in load_waiting(fake.client(), SINCE)] == [1]
    assert [r.url.path for r in fake.requests] == ["/api/v2/tickets"]
