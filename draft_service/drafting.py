"""One ticket's draft: mask, ask WeKnora's reply agent, validate, put the real names back.

Order matters (hard rules 2 and 6): nothing reaches WeKnora unmasked, the WeKnora session is
deleted whatever happens, and the real values go back only into a reply that passed the checks.
"""

from __future__ import annotations

import json
import logging
import re
import textwrap
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from draft_service.note import message_body
from draft_service.tickets import Conversation, TicketView, client_messages
from draft_service.weknora import AgentReply, WeKnoraError
from kb_core.masking import Leak, MaskedText, MaskSession, PiiMasker, join_masked
from kb_core.masking.known import KnownValues

log = logging.getLogger(__name__)


class ReplyAgent(Protocol):
    def create_session(self, ticket_id: int) -> str: ...
    def agent_reply(self, session_id: str, query: MaskedText) -> AgentReply: ...
    def delete_session(self, session_id: str) -> None: ...


@dataclass(frozen=True)
class Draft:
    """A validated reply with the real names back in. Kept in memory only."""

    text: str
    warnings: tuple[str, ...] = ()
    kind: str = (
        ""  # the agent's own labels for its answer ("incident", "check"), when it gives them
    )
    confidence: str = ""


@dataclass(frozen=True)
class Blocked:
    """The reply failed a check and must not be sent. `reason` holds no personal data."""

    reason: str


def known_values(ticket: TicketView, agent_names: Iterable[str]) -> KnownValues:
    """What we already know is personal on this ticket: the client, the company, our agents."""
    people = [name for name in (ticket.client_name, *agent_names) if name]
    return KnownValues(
        people=tuple(dict.fromkeys(people)),
        emails=(ticket.client_email,) if ticket.client_email else (),
        phones=(ticket.client_phone,) if ticket.client_phone else (),
        companies=(ticket.company_name,) if ticket.company_name else (),
    )


def masked_query(
    session: MaskSession, ticket: TicketView, conversations: Iterable[Conversation]
) -> MaskedText:
    """The query as WeKnora's agent expects it (decision 11), masked with one numbering:

    `Subject:<title>.Description:<description>`, then `.Client follow-up:<message>` for each
    public message the client sent afterwards.
    """
    texts = [f"Subject:{ticket.subject}", f"Description:{ticket.description}"]
    texts += [f"Client follow-up:{m}" for m in client_messages(conversations)]
    # "." joins the parts, so a part's own closing full stop is dropped (the last keeps its own)
    texts = [*(t.strip().rstrip(".") for t in texts[:-1]), texts[-1].strip()]
    return join_masked(".", [session.mask(text) for text in texts])


@dataclass(frozen=True)
class Answer:
    """The agent's answer taken apart: the reply text and its `kind` / `confidence` labels."""

    reply: str
    kind: str = ""
    confidence: str = ""
    structured: bool = False


_REPLY_FIELD = re.compile(r"^[ \t]*reply[ \t]*:[ \t]*", re.IGNORECASE | re.MULTILINE)
_LABEL_LINE = re.compile(r"[ \t]*(kind|confidence)[ \t]*:[ \t]*([\w-]{1,30})[ \t]*", re.IGNORECASE)
_LABEL_VALUE = re.compile(r"[\w-]{1,30}")
_FENCE = re.compile(r"^```[a-zA-Z]*[ \t]*\n|\n```[ \t]*$")  # a ```json / ```yaml fence around it
_BLOCK_MARK = re.compile(r"[|>][+-]?[ \t]*\n")
_JSON_LABEL = re.compile(r'"(kind|confidence)"\s*:\s*"([\w-]{1,30})"', re.IGNORECASE)
_JSON_REPLY = re.compile(r'"reply"\s*:\s*"((?:[^"\\]|\\.)*)', re.IGNORECASE | re.DOTALL)
# The agent's working fields after the reply (decision 17): never part of the note.
_AFTER_REPLY = re.compile(
    r"^[ \t]*(guide_sections_used|asked_client_for|notes_for_engineer)[ \t]*:",
    re.IGNORECASE | re.MULTILINE,
)
# WeKnora's source citations, `<kb doc="…" chunk_id="…" kb_id="…" />` (decision 18).
_CITATION = re.compile(r"[ \t]*<kb\b[^>]*>(?:[^<]*</kb>)?", re.IGNORECASE)
# WeKnora's own notice when the model spent its whole output budget before writing anything.
_NO_TEXT_NOTICE = re.compile(r"output limit before any text was produced", re.IGNORECASE)
_ATTEMPTS = 2
NO_REPLY = (
    "its model reached the output limit before writing a reply. Raise the agent's "
    "max_completion_tokens in WeKnora (or reduce its thinking), then generate again."
)


def parse_answer(text: str) -> Answer:
    """The reply agent answers as `kind: ...` / `confidence: ...` / `reply: ...` (decision 16).

    Only the text after `reply:` is the reply, and it ends where the agent's working fields
    (`guide_sections_used`, `asked_client_for`, `notes_for_engineer`) begin (decision 17). The
    lines above it must be nothing but those two labels, or the text is taken whole (an agent
    without this format, or a "Reply:" line that is part of the message).
    """
    text = _FENCE.sub("", text.strip()).strip()
    if text.startswith("{"):
        return _json_answer(text)
    field = _REPLY_FIELD.search(text)
    if field is None:
        return Answer(text)
    labels = {}
    for line in text[: field.start()].splitlines():
        if not line.strip():
            continue
        label = _LABEL_LINE.fullmatch(line)
        if label is None:
            return Answer(text)
        labels[label.group(1).lower()] = label.group(2)
    reply = text[field.end() :]
    after = _AFTER_REPLY.search(reply)
    if after is not None:
        reply = reply[: after.start()]
    block = _BLOCK_MARK.match(reply)  # YAML block text: "reply: |-" and indented lines under it
    if block is not None:
        reply = textwrap.dedent(reply[block.end() :])
    return Answer(reply.strip(), labels.get("kind", ""), labels.get("confidence", ""), True)


def without_citations(reply: str) -> str:
    """The reply without WeKnora's `<kb … />` source tags: they mean nothing to the client."""
    return _CITATION.sub("", reply).strip()


def _label(value: object) -> str:
    return value if isinstance(value, str) and _LABEL_VALUE.fullmatch(value) else ""


def _json_answer(text: str) -> Answer:
    """The same three fields written as a JSON object, whole or cut short inside `reply`."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("reply"), str):
        return Answer(
            data["reply"].strip(), _label(data.get("kind")), _label(data.get("confidence")), True
        )
    labels = {m.group(1).lower(): m.group(2) for m in _JSON_LABEL.finditer(text)}
    cut = _JSON_REPLY.search(text)
    if cut is None:  # cut short before the reply field, or not our format at all
        return Answer(
            "" if labels else text,
            labels.get("kind", ""),
            labels.get("confidence", ""),
            bool(labels),
        )
    return Answer(
        _json_text(cut.group(1)), labels.get("kind", ""), labels.get("confidence", ""), True
    )


def _json_text(body: str) -> str:
    """A JSON string's content, possibly cut off: escapes decoded, a dangling escape dropped."""
    for end in (len(body), len(body) - 1):
        try:
            return str(json.loads(f'"{body[:end]}"')).strip()
        except ValueError:
            continue
    return body.replace("\\n", "\n").strip()


def _no_reply(reply: AgentReply, answer: Answer) -> bool:
    """Cut short before any reply text: WeKnora's notice, or labels with nothing after `reply:`."""
    if not reply.truncated:
        return False
    if answer.structured:
        return not answer.reply
    return _NO_TEXT_NOTICE.search(reply.text) is not None


def _kinds(leaks: Sequence[Leak]) -> str:
    counts = Counter(str(leak.kind) for leak in leaks)
    return ", ".join(f"{kind} x{n}" for kind, n in sorted(counts.items()))


def _ask(agent: ReplyAgent, ticket_id: int, query: MaskedText) -> tuple[AgentReply, bool]:
    """The agent's reply, and whether its session was deleted afterwards."""
    session_id = agent.create_session(ticket_id)
    try:
        reply = agent.agent_reply(session_id, query)
    finally:
        deleted = _delete(agent, ticket_id, session_id)
    return reply, deleted


def _delete(agent: ReplyAgent, ticket_id: int, session_id: str) -> bool:
    try:
        agent.delete_session(session_id)
    except WeKnoraError:
        log.error(
            "WeKnora session not deleted",
            extra={"ticket_id": ticket_id, "session_id": session_id, "outcome": "session_left"},
        )
        return False
    return True


def draft_reply(
    ticket: TicketView,
    conversations: Sequence[Conversation],
    agent_names: Iterable[str],
    agent: ReplyAgent,
    masker: PiiMasker,
) -> Draft | Blocked:
    """Draft a reply for one ticket. Raises `WeKnoraError` when WeKnora cannot be reached."""
    session = masker.session(known_values(ticket, agent_names), ticket.company_id)
    query = masked_query(session, ticket, conversations)
    all_deleted = True
    for attempt in range(1, _ATTEMPTS + 1):  # each attempt has its own session, deleted after use
        reply, deleted = _ask(agent, ticket.id, query)
        all_deleted = all_deleted and deleted
        answer = parse_answer(reply.text)
        if not _no_reply(reply, answer):
            break
        log.warning("no reply text", extra={"ticket_id": ticket.id, "attempt": attempt})
    else:
        raise WeKnoraError(NO_REPLY)
    result = _validated(session, without_citations(answer.reply), all_deleted, reply.truncated)
    if isinstance(result, Draft):
        result = Draft(result.text, result.warnings, answer.kind, answer.confidence)
    outcome = "blocked" if isinstance(result, Blocked) else "drafted"
    log.info("draft finished", extra={"ticket_id": ticket.id, "outcome": outcome})
    return result


def _validated(
    session: MaskSession, reply: str, session_deleted: bool, truncated: bool = False
) -> Draft | Blocked:
    if not message_body(reply):
        return Blocked("WeKnora returned an empty reply.")
    if session.stray_placeholders(reply):
        return Blocked("The reply holds a placeholder that was changed or made up.")
    leaks = session.find_leaks(reply)
    certain = [leak for leak in leaks if leak.echo or leak.layer == 1]
    if certain:
        return Blocked(f"The reply holds personal data from the ticket ({_kinds(certain)}).")
    warnings = []
    if truncated:
        warnings.append(
            "WeKnora marked this reply as cut short (its model reached the output limit). "
            "Read the end before sending, or raise the agent's output limit in WeKnora."
        )
    possible = [leak for leak in leaks if leak not in certain]
    if possible:
        warnings.append(f"Check for example values that look personal ({_kinds(possible)}).")
    if not session_deleted:
        warnings.append("The WeKnora session could not be deleted; remove it in WeKnora.")
    return Draft(session.unmask(reply), tuple(warnings))
