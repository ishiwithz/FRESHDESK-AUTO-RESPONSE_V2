from typing import Any

import psycopg

from kb_core.config import Settings
from kb_core.search import SearchResult, search
from tests.integration.search_corpus import seed_corpus
from tests.support.fake_ai import FakeAI
from tests.support.fake_masker import FakeMasker

type Conn = psycopg.Connection[dict[str, Any]]


def _go(
    db: Conn,
    text: str,
    *,
    company_id: int | None = None,
    module_code: str | None = None,
    scope: str = "all",
    **kw: Any,
) -> tuple[SearchResult, dict[str, Any]]:
    ai = FakeAI()
    ids = seed_corpus(db, ai)
    settings = Settings(_env_file=None, database_url="postgresql://x", ticket_kb_scope=scope)  # type: ignore[call-arg]
    res = search(
        text,
        company_id,
        module_code,
        conn=db,
        ai=ai,
        masker=FakeMasker(),
        settings=settings,
        **kw,
    )
    return res, ids


def _sources(res: SearchResult) -> set[str]:
    return {h.source_id for h in res.guides}


def _tickets(res: SearchResult) -> list[str]:
    return [h.source_id for h in res.tickets]


def test_module_filter_keeps_module(db: Conn) -> None:
    res, _ = _go(db, "leave balance", module_code="ABS")
    main = [h for h in res.guides if h.via != "linked"]
    assert main and {h.source_id for h in main} == {"HBS-HRM-ABS-UGD.pdf"}


def test_module_filter_widens_when_too_few(db: Conn) -> None:
    res, _ = _go(db, "leave balance", module_code="sol", k_guides=10)
    assert len(_sources(res)) > 1
    res, _ = _go(db, "leave balance", module_code="XYZ", k_guides=10)
    assert {"HBS-HRM-ABS-UGD.pdf", "HBS-HRM-PAY-UGD.pdf"} <= _sources(res)


def test_error_message_chunk_first(db: Conn) -> None:
    text = 'Error: "Leave balance is insufficient for the selected leave type" on submit'
    res, ids = _go(db, text)
    assert res.guides[0].chunk_type == "error_messages"
    assert res.guides[0].via == "error_message"
    assert res.guides[0].chunk_id == ids["abs_errors"]
    assert [h.chunk_id for h in res.guides].count(ids["abs_errors"]) == 1


def test_linked_guide_section_appended(db: Conn) -> None:
    res, ids = _go(db, "leave application approval workflow", k_guides=2)
    assert len(res.guides) == 3
    last = res.guides[-1]
    assert last.via == "linked" and last.source_id == "HBS-HRM-SOL-UGD.pdf"
    assert last.chunk_id == ids["sol_eligibility"] and last.score == 0.0
    chunk_ids = [h.chunk_id for h in res.guides]
    assert len(set(chunk_ids)) == len(chunk_ids)


def test_scope_same_company(db: Conn) -> None:
    res, _ = _go(db, "leave balance", company_id=42, scope="same_company")
    assert set(_tickets(res)) == {"T-42-recent", "T-42-edge"}
    res, _ = _go(db, "leave balance", company_id=None, scope="same_company")
    assert res.tickets == []


def test_scope_same_company_first(db: Conn) -> None:
    res, _ = _go(db, "leave balance", company_id=7, scope="same_company_first", k_tickets=3)
    ts = _tickets(res)
    assert ts[0] == "T-7-recent" and len(ts) == 3
    assert set(ts[1:]) <= {"T-42-recent", "T-42-edge"}


def test_scope_all(db: Conn) -> None:
    res, _ = _go(db, "leave balance", company_id=None, scope="all")
    assert {"T-42-recent", "T-7-recent"} <= set(_tickets(res))


def test_five_year_limit_boundary(db: Conn) -> None:
    for scope in ("same_company", "same_company_first", "all"):
        res, _ = _go(db, "leave balance", company_id=42, scope=scope, k_tickets=10)
        ts = _tickets(res)
        assert "T-42-old" not in ts
        assert "T-42-edge" in ts
