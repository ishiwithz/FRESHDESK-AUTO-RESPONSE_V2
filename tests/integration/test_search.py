from typing import Any

import psycopg
import pytest

from kb_core.config import Settings
from kb_core.masking import MaskingUnavailableError
from kb_core.search import ImageRef, SearchResult, search
from tests.integration.search_corpus import seed_corpus
from tests.support.fake_ai import FakeAI
from tests.support.fake_masker import FakeMasker

type Conn = psycopg.Connection[dict[str, Any]]


def _settings() -> Settings:
    return Settings(_env_file=None, database_url="postgresql://x")  # type: ignore[call-arg]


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
    assert "T-42-old" not in {h.source_id for h in res.tickets}


def test_search_masks_before_embedding(db: Conn) -> None:
    text = "jane@example.com says leave balance wrong"
    _, ai, masker, _ = _run(db, text)
    assert masker.inputs == [text]
    assert "<EMAIL_1>" in ai.embed_masked_inputs[0].text
    assert "jane@" not in ai.embed_masked_inputs[0].text
    assert ai.embed_text_inputs == []


def test_search_refuses_without_real_masker(db: Conn) -> None:
    ai = FakeAI()
    with pytest.raises(MaskingUnavailableError):
        search("leave balance", None, None, conn=db, ai=ai, settings=_settings())
    assert ai.call_count == 0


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
    assert len(res.guides) <= 1 and len(res.tickets) <= 1
