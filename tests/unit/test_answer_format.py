"""The shapes the reply agent gives its `kind` / `confidence` / `reply` answer (decision 16).

All three were seen from the owner's agent in the live check of 2026-11-15, whole and cut short.
Since 2026-11-16 the agent also adds working fields after the reply; they stay out (decision 17).
"""

from __future__ import annotations

import pytest

from draft_service.drafting import Answer, parse_answer

REPLY = "Please open **Leave Entry**.\n\n1. Pick the year.\n2. Press Save."


def test_plain_lines() -> None:
    text = f"kind: incident\nconfidence: check\nreply: {REPLY}"
    assert parse_answer(text) == Answer(REPLY, "incident", "check", True)


def test_yaml_block_text() -> None:
    text = (
        "kind: how_to\nconfidence: high\nreply: |-\n"
        "  Please open **Leave Entry**.\n\n  1. Pick the year.\n  2. Press Save.\n"
    )
    assert parse_answer(text) == Answer(REPLY, "how_to", "high", True)


def test_json_object() -> None:
    text = (
        '{\n  "kind": "how_to",\n  "confidence": "check",\n'
        '  "reply": "Please open **Leave Entry**.\\n\\n1. Pick the year.\\n2. Press Save."\n}'
    )
    assert parse_answer(text) == Answer(REPLY, "how_to", "check", True)


WORKING_FIELDS = (
    "guide_sections_used:\n  - c1\n  - c2\n"
    "asked_client_for:\n  - leave year\n"
    "notes_for_engineer: The guide does not name the leave type; confirm it."
)


def test_plain_lines_end_where_the_working_fields_begin() -> None:
    text = f"kind: incident\nconfidence: check\nreply: {REPLY}\n{WORKING_FIELDS}"
    assert parse_answer(text) == Answer(REPLY, "incident", "check", True)


def test_yaml_block_text_ends_where_the_working_fields_begin() -> None:
    text = (
        "kind: how_to\nconfidence: high\nreply: |-\n"
        "  Please open **Leave Entry**.\n\n  1. Pick the year.\n  2. Press Save.\n"
        f"{WORKING_FIELDS}\n"
    )
    assert parse_answer(text) == Answer(REPLY, "how_to", "high", True)


def test_json_object_with_working_fields_gives_the_reply_only() -> None:
    text = (
        '{"kind": "incident", "confidence": "check", "reply": "Open the form.",\n'
        ' "guide_sections_used": ["c1"], "asked_client_for": ["leave year"],\n'
        ' "notes_for_engineer": "Confirm the leave type."}'
    )
    assert parse_answer(text) == Answer("Open the form.", "incident", "check", True)


def test_any_one_working_field_ends_the_reply() -> None:
    text = "kind: how_to\nconfidence: high\nreply: Open the form.\nNotes_For_Engineer : check it"
    assert parse_answer(text) == Answer("Open the form.", "how_to", "high", True)


def test_working_field_names_inside_a_sentence_stay_in_the_reply() -> None:
    reply = "Open the form.\nWe filled notes_for_engineer: nothing else is needed."
    text = f"kind: how_to\nconfidence: high\nreply: {reply}"
    assert parse_answer(text) == Answer(reply, "how_to", "high", True)


def test_json_object_inside_a_code_fence() -> None:
    text = '```json\n{"kind": "how_to", "confidence": "high", "reply": "Open the form."}\n```'
    assert parse_answer(text) == Answer("Open the form.", "how_to", "high", True)


@pytest.mark.parametrize(
    ("tail", "reply"),
    [
        ("Open the form and pick", "Open the form and pick"),  # cut inside the text
        ("Open the form.\\nThen pick\\", "Open the form.\nThen pick"),  # cut inside an escape
        ('Say \\"yes\\" and', 'Say "yes" and'),
    ],
)
def test_json_object_cut_short_inside_the_reply(tail: str, reply: str) -> None:
    text = '{\n  "kind": "how_to",\n  "confidence": "check",\n  "reply": "' + tail
    assert parse_answer(text) == Answer(reply, "how_to", "check", True)


def test_json_object_cut_short_before_the_reply_has_no_reply_text() -> None:
    answer = parse_answer('{\n  "kind": "how_to",\n  "confidence": "che')
    assert answer.reply == "" and answer.structured and answer.kind == "how_to"


def test_text_that_only_starts_with_a_brace_is_taken_whole() -> None:
    text = "{Leave Year} is the placeholder shown on the form."
    assert parse_answer(text) == Answer(text)


def test_label_values_that_are_not_single_words_are_dropped() -> None:
    answer = parse_answer('{"kind": "how to <b>", "confidence": 3, "reply": "Open the form."}')
    assert answer == Answer("Open the form.", "", "", True)
