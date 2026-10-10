import threading
import time
import uuid
from typing import Any

import psycopg
import pytest

from kb_core.db import connect
from kb_core.store import (
    NewChunk,
    NewDocument,
    active_embedding_models,
    active_source_ids,
    get_active,
    inactivate,
    publish_version,
    record_non_indexed,
)
from tests.support.fake_ai import FakeAI

MODEL = "text-embedding-3-large@1024"
type Conn = psycopg.Connection[dict[str, Any]]


def _doc(source_id: str, content_hash: str = "h1") -> NewDocument:
    return NewDocument("guide", source_id, "Title", content_hash, module_code="ABS")


def _chunks(n: int = 2) -> list[NewChunk]:
    texts = [f"text {i}" for i in range(n)]
    vectors = FakeAI().embed_texts(texts)
    return [
        NewChunk(i, "section", t, t, v) for i, (t, v) in enumerate(zip(texts, vectors, strict=True))
    ]


def _sid() -> str:
    return f"t7-{uuid.uuid4().hex[:10]}"


def _rows(db: Conn, sid: str) -> list[dict[str, Any]]:
    return db.execute(
        "SELECT * FROM kb_documents WHERE source_id = %s ORDER BY version", (sid,)
    ).fetchall()


def _chunk_flags(db: Conn, doc_id: uuid.UUID) -> list[bool]:
    rows = db.execute(
        "SELECT is_active FROM kb_chunks WHERE document_id = %s ORDER BY chunk_index", (doc_id,)
    ).fetchall()
    return [r["is_active"] for r in rows]


def test_first_publish_is_version_1_active(db: Conn) -> None:
    sid = _sid()
    doc_id = publish_version(db, _doc(sid), _chunks(), MODEL)
    active = get_active(db, "guide", sid)
    assert active is not None
    assert (active.id, active.version, active.content_hash) == (doc_id, 1, "h1")
    assert _chunk_flags(db, doc_id) == [True, True]
    models = db.execute(
        "SELECT DISTINCT embedding_model FROM kb_chunks WHERE document_id = %s", (doc_id,)
    ).fetchall()
    assert [m["embedding_model"] for m in models] == [MODEL]


def test_second_publish_swaps_atomically(db: Conn) -> None:
    sid = _sid()
    v1 = publish_version(db, _doc(sid), _chunks(), MODEL)
    v2 = publish_version(db, _doc(sid, "h2"), _chunks(), MODEL)
    rows = _rows(db, sid)
    assert [(r["version"], r["status"], r["status_reason"]) for r in rows] == [
        (1, "inactive", "superseded"),
        (2, "active", None),
    ]
    assert _chunk_flags(db, v1) == [False, False]
    assert _chunk_flags(db, v2) == [True, True]
    assert sum(r["status"] == "active" for r in rows) == 1


def test_failed_publish_leaves_old_version_active(db: Conn) -> None:
    sid = _sid()
    v1 = publish_version(db, _doc(sid), _chunks(), MODEL)
    bad = [NewChunk(0, "section", "x", "x", [0.1, 0.2, 0.3])]
    with pytest.raises(psycopg.Error), db.transaction():
        publish_version(db, _doc(sid, "h2"), bad, MODEL)
    active = get_active(db, "guide", sid)
    assert active is not None
    assert active.id == v1
    assert _chunk_flags(db, v1) == [True, True]
    assert len(_rows(db, sid)) == 1


def test_failed_publish_inside_open_transaction_keeps_v1(db: Conn) -> None:
    assert db.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
    sid = _sid()
    v1 = publish_version(db, _doc(sid), _chunks(), MODEL)
    bad = [NewChunk(0, "section", "x", "x", [0.1, 0.2, 0.3])]
    with pytest.raises(psycopg.Error):
        publish_version(db, _doc(sid, "h2"), bad, MODEL)
    active = get_active(db, "guide", sid)
    assert active is not None
    assert active.id == v1
    assert _chunk_flags(db, v1) == [True, True]
    assert [r["version"] for r in _rows(db, sid)] == [1]
    assert db.execute("SELECT 1 AS one").fetchone() == {"one": 1}


def test_db_fixture_rolls_back(db: Conn, migrated_dsn: str) -> None:
    sid = _sid()
    publish_version(db, _doc(sid), _chunks(), MODEL)
    other = connect(migrated_dsn)
    try:
        row = other.execute(
            "SELECT count(*) AS n FROM kb_documents WHERE source_id = %s", (sid,)
        ).fetchone()
    finally:
        other.close()
    assert row == {"n": 0}


def test_version_numbers_never_reused(db: Conn) -> None:
    sid = _sid()
    publish_version(db, _doc(sid), _chunks(), MODEL)
    assert inactivate(db, "guide", sid, "file_removed") is True
    publish_version(db, _doc(sid), _chunks(), MODEL)
    active = get_active(db, "guide", sid)
    assert active is not None
    assert active.version == 2


def test_inactivate_marks_reason_and_chunks(db: Conn) -> None:
    sid = _sid()
    doc_id = publish_version(db, _doc(sid), _chunks(), MODEL)
    docs_before = db.execute("SELECT count(*) AS n FROM kb_documents").fetchone()
    chunks_before = db.execute("SELECT count(*) AS n FROM kb_chunks").fetchone()
    assert inactivate(db, "guide", sid, "file_removed") is True
    row = _rows(db, sid)[0]
    assert (row["status"], row["status_reason"]) == ("inactive", "file_removed")
    assert _chunk_flags(db, doc_id) == [False, False]
    assert inactivate(db, "guide", sid, "file_removed") is False
    assert db.execute("SELECT count(*) AS n FROM kb_documents").fetchone() == docs_before
    assert db.execute("SELECT count(*) AS n FROM kb_chunks").fetchone() == chunks_before


def test_record_non_indexed_keeps_active_version(db: Conn) -> None:
    sid = _sid()
    v1 = publish_version(db, _doc(sid), _chunks(), MODEL)
    held = record_non_indexed(db, _doc(sid, "h2"), "held", "leak_check")
    rows = _rows(db, sid)
    assert [(r["version"], r["status"]) for r in rows] == [(1, "active"), (2, "held")]
    assert rows[1]["id"] == held
    assert rows[1]["status_reason"] == "leak_check"
    active = get_active(db, "guide", sid)
    assert active is not None
    assert active.id == v1


def test_concurrent_publish_keeps_one_active(migrated_dsn: str) -> None:
    sid = _sid()
    errors: list[BaseException] = []

    def work() -> None:
        try:
            conn = connect(migrated_dsn)
            try:
                publish_version(conn, _doc(sid), [], MODEL)
                conn.commit()
            finally:
                conn.close()
        except BaseException as exc:
            errors.append(exc)

    holder = connect(migrated_dsn)
    check = connect(migrated_dsn)
    threads = [threading.Thread(target=work) for _ in range(2)]
    try:
        holder.execute("SELECT pg_advisory_xact_lock(hashtext('guide' || ':' || %s))", (sid,))
        for t in threads:
            t.start()
        deadline = time.monotonic() + 10
        waiting = 0
        while time.monotonic() < deadline:
            row = check.execute(
                "SELECT count(*) AS n FROM pg_stat_activity "
                "WHERE wait_event_type = 'Lock' AND wait_event = 'advisory' "
                "AND datname = current_database()"
            ).fetchone()
            check.rollback()
            assert row is not None
            waiting = row["n"]
            if waiting >= 2:
                break
            time.sleep(0.05)
        assert waiting >= 2, "both publishers should be blocked on the advisory lock"
        holder.rollback()
        for t in threads:
            t.join(timeout=15)
        assert not any(t.is_alive() for t in threads)
        assert errors == []
        rows = _rows(check, sid)
        check.rollback()
    finally:
        holder.close()
        check.close()
    assert sorted(r["version"] for r in rows) == [1, 2]
    assert sum(r["status"] == "active" for r in rows) == 1


def test_autocommit_connection_publish_is_durable(migrated_dsn: str) -> None:
    sid = _sid()
    conn = connect(migrated_dsn, autocommit=True)
    try:
        assert get_active(conn, "guide", sid) is None
        new_id = publish_version(conn, _doc(sid), [], MODEL)
    finally:
        conn.close()
    other = connect(migrated_dsn)
    try:
        active = get_active(other, "guide", sid)
        assert active is not None and active.id == new_id
    finally:
        other.close()


def test_active_embedding_models_and_source_ids(db: Conn) -> None:
    sid = _sid()
    assert active_embedding_models(db, "guide", sid) == set()
    publish_version(db, _doc(sid), _chunks(), MODEL)
    assert active_embedding_models(db, "guide", sid) == {MODEL}
    assert sid in active_source_ids(db, "guide")
    assert sid not in active_source_ids(db, "ticket")
    inactivate(db, "guide", sid, "file_removed")
    assert active_embedding_models(db, "guide", sid) == set()
    assert sid not in active_source_ids(db, "guide")
