"""One ticket's draft: mask, ask WeKnora's reply agent, validate, put the real names back.

Order matters (hard rules 2 and 6): nothing reaches WeKnora unmasked, the WeKnora session is
deleted whatever happens, and the real values go back only into a reply that passed the checks.
"""

from __future__ import annotations

import logging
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
    reply, deleted = _ask(agent, ticket.id, masked_query(session, ticket, conversations))
    result = _validated(session, reply.text, deleted, reply.truncated)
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
