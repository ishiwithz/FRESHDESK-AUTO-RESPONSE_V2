"""The private note (decision 8): `Hi,` / the message / `AI Assistant`.

The agent's reply is plain text or light Markdown. A greeting or sign-off the agent wrote itself is
dropped so the note does not carry two. Everything is HTML-escaped before it becomes the note body.
"""

from __future__ import annotations

import html
import re

from draft_service.tickets import AI_SIGN_OFF

GREETING = "Hi,"

# "Hi," / "Dear Mr. Perera," / "hello": a greeting word, then at most a name, ending in , ! or :
_GREETING_LINE = re.compile(
    r"^(hi|hello|hey|dear|good (morning|afternoon|evening))(?![\w-])([^?\n]{0,60}[,!:]|[.]?)$",
    re.IGNORECASE,
)
_CLOSING_LINE = re.compile(
    r"^(best regards|kind regards|warm regards|regards|thanks|thanks and regards|thank you|"
    r"many thanks|sincerely|yours sincerely|cheers)[,.!]?$",
    re.IGNORECASE,
)
_CLOSING_WINDOW = 4  # a sign-off sits in the last few lines: the closing, a name, a team
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_BLANK_LINES = re.compile(r"\n\s*\n")


def message_body(reply: str) -> str:
    """The reply without a greeting line at its start or a sign-off at its end."""
    lines = [line.rstrip() for line in reply.strip().splitlines()]
    if lines and _GREETING_LINE.match(lines[0].strip()):
        lines = lines[1:]
    while lines and lines[-1].strip().casefold() in ("", AI_SIGN_OFF.casefold()):
        lines.pop()
    filled = [i for i, line in enumerate(lines) if line.strip()]
    for index in filled[-_CLOSING_WINDOW:]:
        if _CLOSING_LINE.match(lines[index].strip()):
            lines = lines[:index]
            break
    return "\n".join(lines).strip()


def note_text(reply: str) -> str:
    """The note as plain text, as the page shows it before it is sent."""
    return f"{GREETING}\n\n{message_body(reply)}\n\n{AI_SIGN_OFF}"


def _paragraph(block: str) -> str:
    escaped = html.escape(block.strip(), quote=False)
    return "<p>" + _BOLD.sub(r"<b>\1</b>", escaped).replace("\n", "<br>") + "</p>"


def note_html(reply: str) -> str:
    """The note as the HTML body of the Freshdesk private note."""
    blocks = [b for b in _BLANK_LINES.split(message_body(reply)) if b.strip()]
    parts = [f"<p>{GREETING}</p>", *(_paragraph(b) for b in blocks), f"<p>{AI_SIGN_OFF}</p>"]
    return "".join(parts)
