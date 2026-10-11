"""search() with the real masker: only masked text leaves, and the allow-list comes from the guides
in the same database connection (synthetic data only)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from kb_core.config import Settings
from kb_core.masking.masker import clear_masker_cache, get_masker
from kb_core.search import fts_query_text, search
from kb_core.store import NewChunk, NewDocument, publish_version
from tests.integration.search_corpus import seed_corpus
from tests.support.fake_ai import FakeAI

type Conn = psycopg.Connection[dict[str, Any]]


@pytest.fixture(autouse=True)
def _fresh_masker_cache() -> Iterator[None]:
    clear_masker_cache()
    yield
    clear_masker_cache()


def _settings(**overrides: Any) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, database_url="postgresql://x", ticket_kb_scope="all", **overrides
    )


def _seeded(db: Conn) -> FakeAI:
    ai = FakeAI()
    seed_corpus(db, ai)
    ai.embed_text_inputs.clear()
    return ai


def test_search_sends_only_masked_text(db: Conn) -> None:
    ai = _seeded(db)

    search(
        "Hi Kasun, np@example.com cannot see leave balance",
        None,
        None,
        conn=db,
        ai=ai,
        settings=_settings(),
    )

    sent = ai.embed_masked_inputs[-1].text
    assert "np@example.com" not in sent and "Kasun" not in sent
    assert sent == "Hi <PERSON_1>, <EMAIL_1> cannot see leave balance"
    assert ai.embed_text_inputs == []


def test_search_allow_list_comes_from_the_guides_in_the_same_connection(db: Conn) -> None:
    ai = _seeded(db)
    chunk = NewChunk(
        0,
        "section",
        "Pick the **Leave Type**.",
        "Pick the **Leave Type**.",
        ai.embed_texts(["Pick the Leave Type"])[0],
        heading_path="PeoplesHR > Absence > 8.1 Leave Entry",
        module_code="ABS",
    )
    doc = NewDocument("guide", "HBS-HRM-ABS-ZZZ.pdf", "Extra", "zzz", module_code="ABS")
    publish_version(db, doc, [chunk], ai.embedding_model_id)
    ai.embed_text_inputs.clear()
    text = "Hi Leave Entry, leave balance"

    search(text, None, None, conn=db, ai=ai, settings=_settings())
    assert ai.embed_masked_inputs[-1].text == text  # the screen name is a product term

    clear_masker_cache()
    file_only = get_masker(settings=_settings()).session()
    search(text, None, None, conn=db, ai=ai, masker=file_only, settings=_settings())
    assert ai.embed_masked_inputs[-1].text == "Hi <PERSON_1>, leave balance"


def test_search_uses_the_client_patterns_of_the_company(db: Conn, tmp_path: Path) -> None:
    patterns = tmp_path / "client_patterns.json"
    patterns.write_text(r'{"42": ["\\d{4}-HQ"]}', encoding="utf-8")
    settings = _settings(masking_client_patterns_file=patterns)
    ai = _seeded(db)

    search("badge 0042-HQ leave balance", 42, None, conn=db, ai=ai, settings=settings)
    assert ai.embed_masked_inputs[-1].text == "badge <EMPLOYEE_ID_1> leave balance"

    search("badge 0042-HQ leave balance", 7, None, conn=db, ai=ai, settings=settings)
    assert ai.embed_masked_inputs[-1].text == "badge 0042-HQ leave balance"


def test_full_text_query_has_no_placeholder_terms(db: Conn) -> None:
    query = fts_query_text(db, "<EMAIL_1> and <PERSON_2> leave balance")

    assert query == "'leav' | 'balanc'"


def test_search_with_a_missing_client_patterns_file_fails_closed(db: Conn, tmp_path: Path) -> None:
    ai = _seeded(db)
    settings = _settings(masking_client_patterns_file=tmp_path / "absent.json")

    with pytest.raises(ValueError, match="MASKING_CLIENT_PATTERNS_FILE"):
        search("leave balance", None, None, conn=db, ai=ai, settings=settings)

    assert ai.call_count == 0
