"""A reply agent that records the masked text it was sent and answers from a script."""

from __future__ import annotations

from collections.abc import Callable

from draft_service.weknora import AgentReply, WeKnoraError
from kb_core.masking import MaskedText


class FakeAgent:
    def __init__(
        self, reply: str | Callable[[str], str] | list[AgentReply] = "Please open Leave Entry."
    ) -> None:
        self._reply = reply  # a list is a script: one AgentReply for each call, in order
        self.queries: list[str] = []
        self.created: list[int] = []
        self.deleted: list[str] = []
        self.fail_reply = False
        self.fail_delete = False
        self.truncated = False

    def create_session(self, ticket_id: int) -> str:
        self.created.append(ticket_id)
        return f"session-{ticket_id}-{len(self.created)}"

    def agent_reply(self, session_id: str, query: MaskedText) -> AgentReply:
        assert isinstance(query, MaskedText)
        self.queries.append(query.text)
        if self.fail_reply:
            raise WeKnoraError("WeKnora POST /agent-chat failed with status 500", 500)
        if isinstance(self._reply, list):
            return self._reply[len(self.queries) - 1]
        text = self._reply(query.text) if callable(self._reply) else self._reply
        return AgentReply(text, self.truncated)

    def delete_session(self, session_id: str) -> None:
        if self.fail_delete:
            raise WeKnoraError("WeKnora DELETE /sessions/{id} failed with status 500", 500)
        self.deleted.append(session_id)
