"""The allow-list built from the guides in the database (synthetic guides only)."""

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from kb_core.config import Settings
from kb_core.masking.allowlist import guide_terms
from kb_core.masking.masker import clear_masker_cache, get_masker
from kb_core.store import NewChunk, NewDocument, publish_version
from tests.support.fake_ai import FakeAI

type Conn = psycopg.Connection[dict[str, Any]]


@pytest.fixture(autouse=True)
def _fresh_masker_cache() -> Iterator[None]:
    clear_masker_cache()
    yield
    clear_masker_cache()


def _publish(db: Conn, ai: FakeAI, doc: NewDocument, heading: str, content: str) -> None:
    chunk = NewChunk(
        0, "section", content, content, ai.embed_texts([content])[0], heading_path=heading
    )
    publish_version(db, doc, [chunk], ai.embedding_model_id)


def test_guide_terms_come_from_modules_headings_and_bold_runs(db: Conn) -> None:
    ai = FakeAI()
    db.execute("INSERT INTO modules (code, name) VALUES ('ZPL', 'Zebra Planner')")
    _publish(
        db,
        ai,
        NewDocument("guide", "HBS-HRM-ABS-UGD.pdf", "Absence", "h1", module_code="ABS"),
        "PeoplesHR > Absence > 8.1 Leave Entry",
        "Pick the **Leave Type** and press **Save**. The **ID** and **2026** are not terms.",
    )
    terms = guide_terms(db)
    assert {"Absence", "Leave Entry", "Leave Type", "Save", "Zebra Planner"} <= set(terms)
    assert "PeoplesHR" not in terms and "8.1 Leave Entry" not in terms
    assert "ID" not in terms and "2026" not in terms
    assert terms == sorted(terms) and len({t.casefold() for t in terms}) == len(terms)


def test_terms_of_inactive_chunks_are_absent(db: Conn) -> None:
    ai = FakeAI()
    doc = NewDocument("guide", "HBS-HRM-ABS-UGD.pdf", "Absence", "h1", module_code="ABS")
    _publish(db, ai, doc, "PeoplesHR > Absence > 9.9 Retired Screen", "Use **Old Label** here.")
    _publish(
        db,
        ai,
        NewDocument("guide", "HBS-HRM-ABS-UGD.pdf", "Absence", "h2", module_code="ABS"),
        "PeoplesHR > Absence > 9.9 Current Screen",
        "Use **New Label** here.",
    )
    terms = guide_terms(db)
    assert {"Current Screen", "New Label"} <= set(terms)
    assert "Retired Screen" not in terms and "Old Label" not in terms


def test_terms_of_ticket_documents_are_absent(db: Conn) -> None:
    ai = FakeAI()
    content = "Customer wrote **Ticket Bold** in the text"
    chunk = NewChunk(
        0, "ticket", content, content, ai.embed_texts([content])[0], heading_path="Ticket Heading"
    )
    publish_version(db, NewDocument("ticket", "T-1", "t", "h"), [chunk], ai.embedding_model_id)
    terms = guide_terms(db)
    assert "Ticket Bold" not in terms and "Ticket Heading" not in terms


def test_get_masker_with_a_connection_keeps_the_guide_terms_unmasked(db: Conn) -> None:
    ai = FakeAI()
    _publish(
        db,
        ai,
        NewDocument("guide", "HBS-HRM-ABS-UGD.pdf", "Absence", "h1", module_code="ABS"),
        "PeoplesHR > Absence > 8.1 Leave Entry",
        "Pick the **Leave Type**.",
    )
    settings = Settings(_env_file=None, database_url="postgresql://x")  # type: ignore[call-arg]
    with_guides = get_masker(db, settings=settings)
    assert with_guides.mask("Hi Leave Entry, pick Leave Type").text == (
        "Hi Leave Entry, pick Leave Type"
    )
    assert get_masker(settings=settings).mask("Hi Leave Entry,").text == "Hi <PERSON_1>,"
