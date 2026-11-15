"""WeKnora client of the draft service: a session per ticket, one agent call, session deleted.

Paths are WeKnora's `/api/v1` (decision 9). `agent_reply` takes `MaskedText` only, so text that
did not go through `kb_core.masking` cannot be sent (hard rule 2). The session title holds only
the ticket ID (hard rule 6).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from kb_core.config import Settings
from kb_core.masking import MaskedText

log = logging.getLogger(__name__)

_ANSWER = "answer"
_ERROR = "error"
_COMPLETE = "complete"


class WeKnoraError(RuntimeError):
    """A WeKnora call failed; `status_code` is the HTTP status when there was one."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ReplyTruncatedError(WeKnoraError):
    """WeKnora marked the agent's answer as truncated; the text is not usable as a draft."""


class _RetryableError(WeKnoraError):
    pass


_RETRY = retry(
    retry=retry_if_exception_type(_RetryableError),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, max=10),
    reraise=True,
)


def _events(lines: Iterable[str]) -> Iterable[dict[str, Any]]:
    """The JSON objects of an SSE stream's `data:` lines; anything else is skipped."""
    for line in lines:
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def read_answer(lines: Iterable[str]) -> str:
    """The agent's answer from its SSE stream.

    The answer is `complete`'s `data.final_content` when WeKnora sends it (the whole reply in one
    piece), otherwise the `answer` chunks joined. Thinking, tool calls and references are
    ignored. A cut-off reply is not a draft, so these are failures: an `error` event; a stream
    that ends without `complete` or a final `done` answer chunk; and an answer WeKnora marks
    `truncated` (its model reached the output limit; seen in the live check of 2026-11-15).
    """
    parts: list[str] = []
    final = ""
    finished = truncated = False
    for event in _events(lines):
        kind = event.get("response_type")
        data = event.get("data")
        data = data if isinstance(data, dict) else {}
        if kind == _ERROR:
            raise WeKnoraError("WeKnora agent reported an error")
        if kind == _ANSWER:
            parts.append(str(event.get("content") or ""))
            finished = finished or bool(event.get("done"))
            truncated = truncated or bool(data.get("truncated"))
        elif kind == _COMPLETE:
            final = str(data.get("final_content") or "")
            finished = True
            break
    if not finished:
        raise WeKnoraError("WeKnora agent stream ended before the reply was complete")
    if truncated:
        raise ReplyTruncatedError(
            "WeKnora cut the reply short: its model reached the output limit. Raise the agent's "
            "maximum output tokens in WeKnora, then draft again."
        )
    return (final or "".join(parts)).strip()


class WeKnoraClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        base = settings.require("weknora_base_url").rstrip("/")
        self._kb_id = settings.require("weknora_kb_id")
        self._agent_id = settings.require("weknora_agent_id")
        self._http = httpx.Client(
            base_url=f"{base}/api/v1",
            # WeKnora answers in the Accept-Language language and falls back to Chinese without it
            headers={
                "X-API-Key": settings.require("weknora_api_key"),
                "Accept-Language": "en-US",
            },
            timeout=httpx.Timeout(180.0, connect=5.0),
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    @_RETRY
    def create_session(self, ticket_id: int) -> str:
        """API 1: a new session whose title is the ticket ID only. Returns the session ID."""
        response = self._send("POST", "/sessions", json={"title": f"ticket-{ticket_id}"})
        body = response.json()
        data = body.get("data", body) if isinstance(body, dict) else {}
        session_id = data.get("id") if isinstance(data, dict) else None
        if not session_id:
            raise WeKnoraError("WeKnora did not return a session ID")
        return str(session_id)

    def agent_reply(self, session_id: str, query: MaskedText) -> str:
        """API 2: the reply agent's answer to the masked ticket. Not retried (one call a draft)."""
        if not isinstance(query, MaskedText):
            raise TypeError("agent_reply takes MaskedText only")
        body: dict[str, Any] = {  # the owner's request structure (decision 11): these three only
            "query": query.text,
            "agent_id": self._agent_id,
            "knowledge_base_ids": [self._kb_id],
        }
        path = f"/agent-chat/{session_id}"
        try:
            with self._http.stream("POST", path, json=body) as response:
                self._check(response, "POST", "/agent-chat")
                return read_answer(response.iter_lines())
        except httpx.TransportError as exc:
            raise WeKnoraError("WeKnora POST /agent-chat could not connect") from exc

    @_RETRY
    def delete_session(self, session_id: str) -> None:
        """Remove the session after use; one that is already gone counts as removed."""
        try:
            self._send("DELETE", f"/sessions/{session_id}", name="/sessions/{id}")
        except WeKnoraError as exc:
            if exc.status_code != 404:
                raise

    def _send(
        self, method: str, path: str, *, name: str | None = None, **kwargs: Any
    ) -> httpx.Response:
        name = name or path
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise _RetryableError(f"WeKnora {method} {name} could not connect") from exc
        self._check(response, method, name)
        return response

    @staticmethod
    def _check(response: httpx.Response, method: str, name: str) -> None:
        status = response.status_code
        if status >= 500:
            raise _RetryableError(f"WeKnora {method} {name} failed with status {status}", status)
        if status >= 400:
            raise WeKnoraError(f"WeKnora {method} {name} failed with status {status}", status)
