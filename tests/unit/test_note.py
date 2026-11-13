from __future__ import annotations

import pytest

from draft_service.note import message_body, note_html, note_text
from draft_service.tickets import has_ai_note


def test_note_text_is_greeting_message_sign_off() -> None:
    assert (
        note_text("Please open Leave Entry.") == "Hi,\n\nPlease open Leave Entry.\n\nAI Assistant"
    )


def test_note_html() -> None:
    reply = "Please open **Leave Entry**.\nThen press Save.\n\nLet us know if it fails."
    assert note_html(reply) == (
        "<p>Hi,</p>"
        "<p>Please open <b>Leave Entry</b>.<br>Then press Save.</p>"
        "<p>Let us know if it fails.</p>"
        "<p>AI Assistant</p>"
    )


def test_note_html_escapes_the_reply() -> None:
    body = note_html('Use <script>alert("x")</script> & press <b>Save</b>.')
    assert "<script>" not in body and "<b>Save</b>" not in body
    assert "&lt;script&gt;" in body and "&amp;" in body


@pytest.mark.parametrize(
    "greeting",
    ["Hi,", "Hello Nimal,", "Dear Mr. Perera,", "Hi Nimal Perera!", "Good morning,", "hello"],
)
def test_greeting_line_of_the_agent_is_dropped(greeting: str) -> None:
    assert message_body(f"{greeting}\n\nPlease open Leave Entry.") == "Please open Leave Entry."


@pytest.mark.parametrize(
    "closing",
    [
        "Best regards,\nSupport Team",
        "Thank you.",
        "Kind regards,\nKasun\nPeoplesHR Support",
        "AI Assistant",
        "Regards,\nAI Assistant\n",
    ],
)
def test_sign_off_of_the_agent_is_dropped(closing: str) -> None:
    assert message_body(f"Please open Leave Entry.\n\n{closing}") == "Please open Leave Entry."


def test_ordinary_first_and_last_lines_are_kept() -> None:
    reply = "Hi-Tech module settings control this.\n\nThanks to the new patch it is fixed."
    assert message_body(reply) == reply


def test_thank_you_in_the_middle_is_kept() -> None:
    reply = "Thank you.\n\nStep 1\nStep 2\nStep 3\nStep 4\nStep 5"
    assert message_body(reply) == reply


def test_our_note_is_recognised_as_the_ai_note() -> None:
    # Freshdesk's body_text of the HTML we post ends with the sign-off
    conversation = {"private": True, "body_text": note_text("Please open Leave Entry.")}
    assert has_ai_note([conversation])
