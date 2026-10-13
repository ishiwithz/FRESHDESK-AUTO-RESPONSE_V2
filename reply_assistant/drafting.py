"""Mask a ticket, search the guides, draft a reply and check it (spec section 4.2)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from kb_core.ai import AIClient, JsonAnswer
from kb_core.config import Settings
from kb_core.masking import MaskedText, MaskSession, PiiMasker, join_masked
from kb_core.search import Hit
from reply_assistant.tickets import TicketView

log = logging.getLogger(__name__)

PROMPT_FILE = Path(__file__).parent / "prompts" / "draft.md"
MAX_HIT_CHARS = 6000
MAX_QUERY_CHARS = 4000
K_GUIDES = 6
REPLY_GREETING = "Hi,"
REPLY_SIGNATURE = "AI Auto Reply Agent"
GREETING_SPAN = 60  # a "," or "!" within this many characters ends a greeting
GREETING_WORDS = 6  # a greeting line with no such mark is this short at most
_GREETING_LINE = re.compile(r"(hi|hello|dear|good\s+(morning|afternoon|evening))\b", re.IGNORECASE)
_SIGN_OFFS = frozenset(
    {
        "ai auto reply agent",
        "regards",
        "best regards",
        "kind regards",
        "warm regards",
        "thanks",
        "thank you",
        "sincerely",
    }
)

type Kind = Literal["how_to", "incident", "unclear"]
type Confidence = Literal["high", "check", "low"]
type Searcher = Callable[[str, int, MaskSession], list[Hit]]

DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "kind",
        "confidence",
        "reply",
        "guide_sections_used",
        "asked_client_for",
        "notes_for_engineer",
    ],
    "properties": {
        "kind": {"type": "string", "enum": ["how_to", "incident", "unclear"]},
        "confidence": {"type": "string", "enum": ["high", "check", "low"]},
        "reply": {"type": "string"},
        "guide_sections_used": {"type": "array", "items": {"type": "string"}},
        "asked_client_for": {"type": "array", "items": {"type": "string"}},
        "notes_for_engineer": {"type": "string"},
    },
}


class DraftOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Kind
    confidence: Confidence
    reply: str
    guide_sections_used: list[str]
    asked_client_for: list[str]
    notes_for_engineer: str


@dataclass
class Draft:
    """One draft version. Holds masked text only, so it may be stored (spec section 4.4)."""

    version: int
    masked_reply: str
    kind: str
    confidence: str
    sections: list[str]  # "Title > heading" of the guide sections used
    asked: list[str]
    notes: str  # masked; for the engineer only
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    blocked: str | None = None  # why Approve is blocked, if it is
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


@dataclass
class Prepared:
    """A ticket masked in one session. Memory only: the session holds the real values."""

    view: TicketView
    session: MaskSession = field(repr=False)
    parts: list[MaskedText] = field(repr=False)
    source_hash: str

    @property
    def conversation(self) -> MaskedText:
        return join_masked("\n\n", self.parts)


def prepare(view: TicketView, masker: PiiMasker) -> Prepared:
    """Mask the subject and every public message, oldest first, in one session."""
    session = masker.session(view.known, view.company_id)
    parts = [session.mask(f"Subject: {view.subject}")]
    for message in view.messages:
        label = "Client wrote" if message.author == "client" else "Support replied"
        parts.append(session.mask(f"{label}:\n{message.body}"))
    digest = hashlib.sha256("\x00".join(p.text for p in parts).encode()).hexdigest()
    return Prepared(view, session, parts, digest)


def search_query(view: TicketView) -> str:
    """The latest client message first, then the subject and the first message."""
    client = [m.body for m in view.messages if m.author == "client"]
    parts = [client[-1]] if client else []
    parts.append(view.subject)
    if len(client) > 1:
        parts.append(client[0])
    return "\n".join(parts)[:MAX_QUERY_CHARS]


def section_label(hit: Hit) -> str:
    return f"{hit.title} > {hit.heading_path}" if hit.heading_path else hit.title


def instructions(hits: Sequence[Hit]) -> str:
    """The prompt file and the guide sections (guide text, not ticket text)."""
    blocks = [PROMPT_FILE.read_text(encoding="utf-8"), "## Guide sections"]
    if not hits:
        blocks.append("(No guide section was found for this ticket.)")
    for hit in hits:
        content = hit.content[:MAX_HIT_CHARS]
        blocks.append(f"### id: {hit.chunk_id}\nSection: {section_label(hit)}\n\n{content}")
    return "\n\n".join(blocks)


def cost(answer: JsonAnswer, settings: Settings) -> float | None:
    pin, pout = settings.draft_price_input_per_mtok, settings.draft_price_output_per_mtok
    if pin is None or pout is None:
        return None
    return round((answer.input_tokens * pin + answer.output_tokens * pout) / 1_000_000, 5)


def _ask(ai: AIClient, prompt: MaskedText, rules: str) -> tuple[DraftOut | None, JsonAnswer]:
    """The model's draft; one retry on a malformed answer, then None."""
    total_in = total_out = 0
    text = ""
    for _ in range(2):
        answer = ai.draft_json(prompt, rules, DRAFT_SCHEMA, "reply_draft")
        total_in += answer.input_tokens
        total_out += answer.output_tokens
        text = answer.text
        try:
            out = DraftOut.model_validate(json.loads(text))
        except (ValueError, ValidationError):
            log.warning("draft answer malformed")
            continue
        return out, JsonAnswer(text=text, input_tokens=total_in, output_tokens=total_out)
    return None, JsonAnswer(text=text, input_tokens=total_in, output_tokens=total_out)


def check(
    out: DraftOut, hits: Sequence[Hit], session: MaskSession
) -> tuple[DraftOut, list[str], str | None]:
    """Grounding check, then the leak gate (decision 67). Returns the draft, its section labels
    and why Approve is blocked (None when it is not)."""
    by_id = {str(h.chunk_id): h for h in hits}
    used = [i for i in dict.fromkeys(out.guide_sections_used) if i in by_id]
    confidence = out.confidence
    if out.kind == "how_to" and not used and confidence == "high":
        confidence = "check"
    blocked = None
    if any(leak.echo or leak.layer == 1 for leak in session.find_leaks(out.reply)):
        blocked = "draft contains personal data from the ticket; edit or reject it"
    elif session.stray_placeholders(out.reply):
        blocked = "draft holds a placeholder the ticket never had; edit or reject it"
    if blocked:
        confidence = "low"
    fixed = out.model_copy(update={"guide_sections_used": used, "confidence": confidence})
    return fixed, [section_label(by_id[i]) for i in used], blocked


def _after_greeting(line: str) -> str:
    """The first line without its greeting. A line that does not start with a greeting word is
    kept as it is. Otherwise: with a "," or "!" in its first 60 characters, the text after the mark
    stays (it may be empty); with no such mark, a short line (up to 6 words) is only a greeting and
    a longer one is kept, since it carries content."""
    text = line.strip()
    if not _GREETING_LINE.match(text):
        return line
    marks = [i for i in (text.find(","), text.find("!")) if 0 <= i < GREETING_SPAN]
    if marks:
        return text[min(marks) + 1 :].strip()
    return "" if len(text.split()) <= GREETING_WORDS else line


def format_reply(body: str) -> str:
    """The fixed reply format: "Hi," above the body and the signature below it. A greeting or a
    sign-off the model wrote anyway is dropped first. An empty body stays empty."""
    lines = body.strip().splitlines()
    if lines:
        lines[0] = _after_greeting(lines[0])
    while True:
        while lines and not lines[-1].strip():
            lines.pop()
        if lines and lines[-1].strip().rstrip(",.!").rstrip().lower() in _SIGN_OFFS:
            lines.pop()
        else:
            break
    text = "\n".join(lines).strip()
    return f"{REPLY_GREETING}\n\n{text}\n\n{REPLY_SIGNATURE}" if text else ""


def warnings(session: MaskSession, masked_reply: str) -> list[tuple[str, str]]:
    """New values in a draft (usually invented examples): shown to the reviewer, not blocking."""
    return [
        (leak.kind, leak.value)
        for leak in session.find_leaks(masked_reply)
        if not leak.echo and leak.layer != 1
    ]


def _unusable(version: int, answer: JsonAnswer, price: float | None, why: str) -> Draft:
    """A draft that cannot be approved: no reply text, so the engineer writes it manually."""
    return Draft(
        version=version,
        masked_reply="",
        kind="unclear",
        confidence="low",
        sections=[],
        asked=[],
        notes=f"{why}; write this reply manually.",
        input_tokens=answer.input_tokens,
        output_tokens=answer.output_tokens,
        cost_usd=price,
        blocked="no usable draft",
    )


def draft(
    prepared: Prepared,
    ai: AIClient,
    searcher: Searcher,
    settings: Settings,
    *,
    version: int = 1,
) -> Draft:
    """One draft version for a prepared ticket. The model writes the body only; format_reply adds
    the greeting and the signature before the leak gate runs."""
    session = prepared.session
    hits = searcher(search_query(prepared.view), prepared.view.company_id, session)
    out, answer = _ask(ai, prepared.conversation, instructions(hits))
    price = cost(answer, settings)
    if out is None:
        return _unusable(version, answer, price, "The model returned malformed JSON twice")
    reply = format_reply(out.reply)
    if not reply:
        return _unusable(version, answer, price, "The model's reply had no body")
    checked, labels, blocked = check(out.model_copy(update={"reply": reply}), hits, session)
    log.info(
        "draft made",
        extra={
            "ticket_id": prepared.view.id,
            "version": version,
            "kind": checked.kind,
            "confidence": checked.confidence,
            "hits": len(hits),
            "blocked": blocked is not None,
        },
    )
    return Draft(
        version=version,
        masked_reply=checked.reply,
        kind=checked.kind,
        confidence=checked.confidence,
        sections=labels,
        asked=checked.asked_client_for,
        notes=checked.notes_for_engineer,
        input_tokens=answer.input_tokens,
        output_tokens=answer.output_tokens,
        cost_usd=price,
        blocked=blocked,
    )
