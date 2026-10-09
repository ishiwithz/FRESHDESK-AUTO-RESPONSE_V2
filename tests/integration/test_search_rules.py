from datetime import date
from typing import Any

import numpy as np
import psycopg
import pytest

from kb_core.config import Settings
from kb_core.search import SearchResult, search
from kb_core.store import NewDocument, publish_version
from tests.integration.search_corpus import _chunk, seed_corpus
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


def test_error_message_boost_beats_hybrid_rank(db: Conn, monkeypatch: pytest.MonkeyPatch) -> None:
    base = "leave application approval workflow routes request manager"
    text = " ".join([base] * 3) + ' "From date cannot be later than To date"'
    monkeypatch.setattr("kb_core.search.MAX_BOOSTED", 0)  # bypass the boost: pure hybrid order
    res, ids = _go(db, text, k_guides=1)
    assert res.guides[0].chunk_id == ids["leave_application"]  # hybrid #1 is another chunk
    monkeypatch.undo()
    res, ids = _go(db, text, k_guides=1)
    assert res.guides[0].chunk_id == ids["abs_errors"]
    assert res.guides[0].via == "error_message"


def _error_guide(db: Conn, ai: FakeAI, name: str, content: str) -> None:
    chunk = _chunk(ai, 0, "Messages", content, chunk_type="error_messages")
    publish_version(
        db,
        NewDocument("guide", name, name, name, module_code="ABS"),
        [chunk],
        ai.embedding_model_id,
    )


def _go_with(db: Conn, setup: Any, text: str, **kw: Any) -> SearchResult:
    ai = FakeAI()
    seed_corpus(db, ai)
    setup(ai)
    settings = Settings(_env_file=None, database_url="postgresql://x", ticket_kb_scope="all")  # type: ignore[call-arg]
    return search(text, None, None, conn=db, ai=ai, masker=FakeMasker(), settings=settings, **kw)


def test_boost_cap_two(db: Conn) -> None:
    lines = {
        "G-A": "payroll run failed please retry",
        "G-B": "contact administrator for assistance now",
        "G-C": "operation could not be completed",
    }

    def setup(ai: FakeAI) -> None:
        for name, line in lines.items():
            _error_guide(db, ai, name, line)

    res = _go_with(db, setup, " ; ".join(lines.values()), k_guides=5)
    boosted = [h.source_id for h in res.guides if h.via == "error_message"]
    assert boosted == ["G-B", "G-C"]  # longest two, third dropped from the boost
    assert [h.via for h in res.guides[:2]] == ["error_message"] * 2


def test_duplicate_line_counted_once(db: Conn) -> None:
    def setup(ai: FakeAI) -> None:
        _error_guide(
            db, ai, "G-D", "operation could not be completed\noperation could not be completed"
        )
        _error_guide(db, ai, "G-E", "contact administrator for assistance now")

    res = _go_with(
        db, setup, "operation could not be completed contact administrator for assistance now"
    )
    boosted = [h.source_id for h in res.guides if h.via == "error_message"]
    assert boosted == ["G-E", "G-D"]


def _link_guide(db: Conn, ai: FakeAI, code: str, texts: list[str]) -> None:
    chunks = [_chunk(ai, i, f"{code} {i}", t, module="ABS") for i, t in enumerate(texts)]
    publish_version(
        db,
        NewDocument("guide", f"{code}-UGD.pdf", code, code, module_code="ABS"),
        chunks,
        ai.embedding_model_id,
    )
    db.execute(
        "INSERT INTO kb_document_links (from_document, target_code) "
        "SELECT id, %s FROM kb_documents "
        "WHERE source_id = 'HBS-HRM-ABS-UGD.pdf' AND status = 'active'",
        (code,),
    )


def test_linked_guides_ordered_by_distance(db: Conn) -> None:
    def setup(ai: FakeAI) -> None:
        _link_guide(db, ai, "HBS-HRM-PAY", ["payroll"])

    base = " ".join(["leave application approval workflow routes request manager"] * 3)
    near_pay = _go_with(db, setup, base + " payroll payroll payroll payroll", k_guides=2)
    near_sol = _go_with(
        db, setup, base + " eligibility eligibility eligibility eligibility", k_guides=2
    )
    pay = [h.source_id for h in near_pay.guides if h.via == "linked"]
    sol = [h.source_id for h in near_sol.guides if h.via == "linked"]
    assert pay[0] == "HBS-HRM-PAY-UGD.pdf" and sol[0] == "HBS-HRM-SOL-UGD.pdf"


def test_linked_guide_with_hit_adds_nothing(db: Conn) -> None:
    def setup(ai: FakeAI) -> None:
        _link_guide(db, ai, "HBS-HRM-TWO", ["quarterly zebra widget alpha", "unrelated beta gamma"])

    res = _go_with(db, setup, "leave application quarterly zebra widget alpha", k_guides=3)
    sources = [h.source_id for h in res.guides if h.via != "linked"]
    assert "HBS-HRM-TWO-UGD.pdf" in sources and "HBS-HRM-ABS-UGD.pdf" in sources
    assert all(h.source_id != "HBS-HRM-TWO-UGD.pdf" for h in res.guides if h.via == "linked")


def test_module_code_is_stripped_and_uppercased(db: Conn) -> None:
    res, _ = _go(db, "leave balance", module_code=" abs ")
    main = [h for h in res.guides if h.via != "linked"]
    assert main and {h.source_id for h in main} == {"HBS-HRM-ABS-UGD.pdf"}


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
    q = "leave balance wrong for casual leave"
    res, _ = _go(db, q, company_id=42, scope="all", k_tickets=3)
    assert _tickets(res)[0] == "T-7-recent"  # without the rule the other company wins
    res, _ = _go(db, q, company_id=42, scope="same_company_first", k_tickets=3)
    ts = _tickets(res)
    assert set(ts[:2]) == {"T-42-recent", "T-42-edge"}
    assert ts[2] == "T-7-recent"


def test_scope_all(db: Conn) -> None:
    res, _ = _go(db, "leave balance", company_id=None, scope="all")
    assert {"T-42-recent", "T-7-recent"} <= set(_tickets(res))


def test_five_year_limit_boundary(db: Conn) -> None:
    for scope in ("same_company", "same_company_first", "all"):
        res, _ = _go(db, "leave balance", company_id=42, scope=scope, k_tickets=10)
        ts = _tickets(res)
        assert "T-42-old" not in ts
        assert "T-42-edge" in ts


def test_vector_query_plan_sorts(db: Conn) -> None:
    import json

    seed_corpus(db, FakeAI())
    db.execute("ANALYZE kb_chunks")

    from kb_core.search import _GUIDE_FILTER, _VECTOR_SQL

    q = np.asarray([0.01] * 1024, dtype=np.float32)
    db.execute("SET LOCAL enable_seqscan = off")
    db.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
    sql = "EXPLAIN (FORMAT JSON) " + _VECTOR_SQL.format(filter=_GUIDE_FILTER)
    plan = db.execute(sql, {"q": q, "n": 30}).fetchone()
    assert plan is not None
    raw = next(iter(plan.values()))
    root = (raw if isinstance(raw, list) else json.loads(raw))[0]["Plan"]
    assert root["Node Type"] == "Sort"  # outer ORDER BY must survive above the CTE scan


def test_same_company_first_rest_excludes_own_company(db: Conn) -> None:
    ai = FakeAI()
    seed_corpus(db, ai)
    for i in range(90):
        sid = f"T-42-extra-{i}"
        publish_version(
            db,
            NewDocument("ticket", sid, sid, sid, module_code="ABS", company_id=42),
            [
                _chunk(
                    ai,
                    0,
                    None,
                    f"leave balance casual w{i} x{i % 7}",
                    chunk_type="ticket",
                    company_id=42,
                    closed_at=date.today(),
                )
            ],
            ai.embedding_model_id,
        )
    settings = Settings(
        _env_file=None, database_url="postgresql://x", ticket_kb_scope="same_company_first"
    )  # type: ignore[call-arg]
    res = search(
        "leave balance wrong for casual leave",
        42,
        "ABS",
        conn=db,
        ai=ai,
        masker=FakeMasker(),
        settings=settings,
        k_tickets=300,
    )
    companies = [h.company_id for h in res.tickets]
    first_other = next(i for i, c in enumerate(companies) if c != 42)
    assert all(c != 42 for c in companies[first_other:])
    ids_ = [h.chunk_id for h in res.tickets]
    assert len(set(ids_)) == len(ids_)
