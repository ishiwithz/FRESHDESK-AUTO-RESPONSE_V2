from typing import Any

import psycopg
import pytest

from kb_core.config import Settings
from kb_core.masking.masker import clear_masker_cache
from kb_core.search import ImageRef, SearchResult, fts_query_text, full_text_candidates, search
from tests.integration.search_corpus import seed_corpus
from tests.support.fake_ai import FakeAI
from tests.support.fake_masker import FakeMasker

type Conn = psycopg.Connection[dict[str, Any]]


def _settings() -> Settings:
    return Settings(_env_file=None, database_url="postgresql://x", ticket_kb_scope="all")  # type: ignore[call-arg]


def _run(db: Conn, text: str, **kw: Any) -> tuple[SearchResult, FakeAI, FakeMasker, dict[str, Any]]:
    ai, masker = FakeAI(), FakeMasker()
    ids = seed_corpus(db, ai)
    ai.embed_text_inputs.clear()
    res = search(
        text,
        kw.pop("company_id", None),
        None,
        conn=db,
        ai=ai,
        masker=masker,
        settings=_settings(),
        **kw,
    )
    return res, ai, masker, ids


def test_guide_hybrid_finds_relevant_section(db: Conn) -> None:
    res, *_ = _run(db, "leave balance not showing")
    top = res.guides[0]
    assert top.heading_path is not None and "Leave Balance" in top.heading_path
    assert top.via == "hybrid" and top.score > 0


def test_inactive_chunks_never_returned(db: Conn) -> None:
    res, *_ = _run(db, "zebracorn")
    assert all("zebracorn" not in h.content for h in res.guides + res.tickets)


def test_hit_carries_document_and_images(db: Conn) -> None:
    ai, masker = FakeAI(), FakeMasker()
    ids = seed_corpus(db, ai)
    db.execute(
        "INSERT INTO kb_images (image_hash, kind, file_path) VALUES ('abc', 'screenshot', 'a.png')"
    )
    db.execute(
        "INSERT INTO kb_chunk_images (chunk_id, image_hash, position) VALUES (%s, 'abc', 0)",
        (ids["leave_balance"],),
    )
    res = search(
        "leave balance not showing",
        None,
        None,
        conn=db,
        ai=ai,
        masker=masker,
        settings=_settings(),
    )
    hit = next(h for h in res.guides if h.chunk_id == ids["leave_balance"])
    assert hit.source_id == "HBS-HRM-ABS-UGD.pdf" and hit.title == "Absence"
    assert hit.images == (ImageRef("abc", "screenshot", "a.png", 0),)


def test_tickets_returned_with_closed_at(db: Conn) -> None:
    res, *_ = _run(db, "leave balance not showing")
    assert res.tickets
    assert all(h.source_id.startswith("T-") and h.closed_at is not None for h in res.tickets)
    got = {h.source_id for h in res.tickets}
    assert "T-42-old" not in got and "T-42-edge" in got


def test_search_masks_before_embedding(db: Conn) -> None:
    text = "jane@example.com says leave balance wrong"
    _, ai, masker, _ = _run(db, text)
    assert masker.inputs == [text]
    assert "<EMAIL_1>" in ai.embed_masked_inputs[0].text
    assert "jane@" not in ai.embed_masked_inputs[0].text
    assert ai.embed_text_inputs == []


def test_search_without_a_masker_uses_the_real_default_masker(
    db: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kb_core.masking.masker.get_settings", _settings)
    clear_masker_cache()
    try:
        ai = FakeAI()
        seed_corpus(db, ai)
        ai.embed_text_inputs.clear()
        search("jane@example.com leave balance", None, None, conn=db, ai=ai, settings=_settings())
    finally:
        clear_masker_cache()
    assert [m.text for m in ai.embed_masked_inputs] == ["<EMAIL_1> leave balance"]
    assert ai.embed_text_inputs == []


@pytest.mark.parametrize("text", ["", "   "])
def test_empty_text_returns_nothing_without_ai_calls(db: Conn, text: str) -> None:
    res, ai, masker, _ = _run(db, text)
    assert res == SearchResult([], [])
    assert ai.call_count == 0 and masker.inputs == []


def test_stopword_only_query(db: Conn) -> None:
    res, *_ = _run(db, "the and ??")
    assert res.guides


def test_query_with_tsquery_syntax(db: Conn) -> None:
    res, *_ = _run(db, "leave' : & | ! ( ) <-> \\ balance")
    assert any(h.heading_path and "Leave Balance" in h.heading_path for h in res.guides)


def test_k_limits(db: Conn) -> None:
    res, *_ = _run(db, "leave balance", k_guides=1, k_tickets=1)
    assert len([h for h in res.guides if h.via != "linked"]) == 1 and len(res.tickets) == 1


def _add_guide_chunk(db: Conn, ai: FakeAI, content: str) -> Any:
    from kb_core.store import NewChunk, NewDocument, publish_version

    doc = publish_version(
        db,
        NewDocument("guide", "HBS-HRM-ABS-ZZZ.pdf", "Extra", "zzz", module_code="ABS"),
        [NewChunk(0, "section", content, content, ai.embed_texts([content])[0], "9 Extra", None)],
        ai.embedding_model_id,
    )
    return db.execute("SELECT id FROM kb_chunks WHERE document_id = %s", (doc,)).fetchone()["id"]  # type: ignore[index]


def test_full_text_matches_stemmed_terms(db: Conn) -> None:
    ai = FakeAI()
    seed_corpus(db, ai)
    cid = _add_guide_chunk(db, ai, "The employee record was agreed by the manager")
    assert cid in full_text_candidates(db, "employee", "guide")
    assert cid in full_text_candidates(db, "agreed", "guide")
    full_text_candidates(db, '"check-in time"', "guide")


def test_negated_terms_do_not_match_everything(db: Conn) -> None:
    ai = FakeAI()
    ids = seed_corpus(db, ai)
    got = full_text_candidates(db, "leave -2 days", "guide")
    assert ids["pay_tax"] not in got and ids["sol_eligibility"] not in got
    assert ids["leave_balance"] in got


NOT_TERM_INPUTS = [
    "Hi team - leave balance is not updated",
    "Leave Application - Error when submitting",
    "balance shows (-2)",
    "01/10/2026 - 05/10/2026",
    'Monitor is 24" wide and the leave balance screen shows wrong days',
]


@pytest.mark.parametrize("text", NOT_TERM_INPUTS)
def test_ticket_text_never_produces_not_terms(db: Conn, text: str) -> None:
    query = fts_query_text(db, text)
    assert "!" not in query


def test_unmatched_quote_still_matches_leave_balance(db: Conn) -> None:
    ids = seed_corpus(db, FakeAI())
    text = 'Monitor is 24" wide and the leave balance screen shows wrong days'
    assert ids["leave_balance"] in full_text_candidates(db, text, "guide")
