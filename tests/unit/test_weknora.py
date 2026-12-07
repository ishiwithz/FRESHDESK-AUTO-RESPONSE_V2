from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from draft_service.weknora import AgentReply, WeKnoraClient, WeKnoraError, read_answer
from kb_core.config import Settings
from kb_core.masking import issue_masked_text

Handler = Callable[[httpx.Request], httpx.Response]


def settings(agent_id: str | None = "agent-1") -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://x",
        weknora_base_url="http://weknora.test:8080/",
        weknora_api_key="key-1",
        weknora_kb_id="kb-1",
        weknora_agent_id=agent_id,
    )


def client(handler: Handler, agent_id: str | None = "agent-1") -> WeKnoraClient:
    return WeKnoraClient(settings(agent_id), httpx.MockTransport(handler))


def sse(*events: dict[str, object]) -> str:
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events)


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    for method in (WeKnoraClient.create_session, WeKnoraClient.delete_session):
        monkeypatch.setattr(method.retry, "sleep", lambda seconds: None)  # type: ignore[attr-defined]


def test_create_session_sends_ticket_id_only_and_the_api_key(clean_env: None) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"success": True, "data": {"id": "s-9"}})

    assert client(handler).create_session(10231) == "s-9"
    request = seen[0]
    assert (request.method, request.url.path) == ("POST", "/api/v1/sessions")
    assert request.headers["X-API-Key"] == "key-1"
    assert request.headers["Accept-Language"] == "en-US"  # or WeKnora answers in Chinese
    assert json.loads(request.content) == {"title": "ticket-10231"}


def test_create_session_without_an_id_is_an_error(clean_env: None) -> None:
    with pytest.raises(WeKnoraError, match="session ID"):
        client(lambda r: httpx.Response(201, json={"success": True, "data": {}})).create_session(1)


def test_create_session_retries_a_server_error(clean_env: None) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(503)
        return httpx.Response(201, json={"data": {"id": "s-1"}})

    assert client(handler).create_session(1) == "s-1"
    assert len(calls) == 3


def test_client_error_is_not_retried(clean_env: None) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401)

    with pytest.raises(WeKnoraError) as exc:
        client(handler).create_session(1)
    assert exc.value.status_code == 401 and len(calls) == 1


def test_agent_reply_sends_the_masked_query_and_joins_the_answer(clean_env: None) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        stream = sse(
            {"response_type": "agent_query", "content": ""},
            {"response_type": "thinking", "content": "looking it up"},
            {"response_type": "answer", "content": "Please open "},
            {"response_type": "answer", "content": "Leave Entry.", "done": True},
            {"response_type": "references", "content": ""},
            {"response_type": "complete", "content": ""},
        )
        return httpx.Response(200, text=stream, headers={"content-type": "text/event-stream"})

    reply = client(handler).agent_reply("s-9", issue_masked_text("<PERSON_1> cannot apply leave"))

    assert reply == AgentReply("Please open Leave Entry.")
    request = seen[0]
    assert (request.method, request.url.path) == ("POST", "/api/v1/agent-chat/s-9")
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {
        "query": "<PERSON_1> cannot apply leave",
        "agent_id": "agent-1",
        "knowledge_base_ids": ["kb-1"],
    }


def test_missing_agent_id_is_reported(clean_env: None) -> None:
    from kb_core.config import MissingSettingError

    with pytest.raises(MissingSettingError, match="WEKNORA_AGENT_ID"):
        client(lambda r: httpx.Response(200), agent_id=None)


def test_agent_reply_refuses_plain_text(clean_env: None) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    with pytest.raises(TypeError, match="MaskedText"):
        client(handler).agent_reply("s", "Nimal cannot apply leave")  # type: ignore[arg-type]
    assert calls == []


def test_agent_reply_http_error_is_not_retried(clean_env: None) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500)

    with pytest.raises(WeKnoraError):
        client(handler).agent_reply("s", issue_masked_text("q"))
    assert len(calls) == 1


def test_read_answer_error_event() -> None:
    lines = sse({"response_type": "answer", "content": "x"}, {"response_type": "error"})
    with pytest.raises(WeKnoraError, match="reported an error"):
        read_answer(lines.splitlines())


def test_read_answer_cut_off_stream() -> None:
    lines = sse({"response_type": "answer", "content": "Please open"})
    with pytest.raises(WeKnoraError, match="before the reply was complete"):
        read_answer(lines.splitlines())


def test_read_answer_skips_lines_that_are_not_events() -> None:
    lines = ["event: message", ": ping", "data: not json", "data: [DONE]", "data: [1]"]
    lines += sse({"response_type": "answer", "content": " ok ", "done": True}).splitlines()
    assert read_answer(lines).text == "ok"


def test_delete_session(clean_env: None) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True})

    client(handler).delete_session("s-9")
    assert (seen[0].method, seen[0].url.path) == ("DELETE", "/api/v1/sessions/s-9")


def test_delete_session_already_gone_is_fine(clean_env: None) -> None:
    client(lambda r: httpx.Response(404)).delete_session("s-9")


def test_delete_session_other_error_raises(clean_env: None) -> None:
    with pytest.raises(WeKnoraError):
        client(lambda r: httpx.Response(403)).delete_session("s-9")


def test_missing_kb_id_is_reported(clean_env: None) -> None:
    from kb_core.config import MissingSettingError

    incomplete = Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://x",
        weknora_base_url="http://weknora.test",
        weknora_api_key="k",
    )
    with pytest.raises(MissingSettingError, match="WEKNORA_KB_ID"):
        WeKnoraClient(incomplete)


def test_read_answer_prefers_the_final_content_of_complete() -> None:
    lines = sse(
        {"response_type": "thinking", "content": "Please open Leave"},
        {"response_type": "answer", "content": "Please open", "done": True, "data": {}},
        {"response_type": "complete", "data": {"final_content": "Please open Leave Entry. "}},
    )
    assert read_answer(lines.splitlines()).text == "Please open Leave Entry."


def test_read_answer_without_final_content_joins_the_chunks() -> None:
    lines = sse(
        {"response_type": "answer", "content": "Please open "},
        {"response_type": "answer", "content": "Leave Entry.", "done": True},
        {"response_type": "complete", "data": {"final_content": ""}},
    )
    assert read_answer(lines.splitlines()).text == "Please open Leave Entry."


def test_read_answer_truncated_reply_is_returned_and_flagged() -> None:
    lines = sse(
        {"response_type": "thinking", "content": "long thinking that used the output budget"},
        {
            "response_type": "answer",
            "content": "Sorry, this answer was cut short.",
            "done": True,
            "data": {"truncated": True},
        },
        {"response_type": "complete", "data": {"final_content": "To add a pay item, open"}},
    )
    assert read_answer(lines.splitlines()) == AgentReply("To add a pay item, open", truncated=True)
