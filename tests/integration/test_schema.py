from typing import Any

import numpy
import psycopg
import pytest
from alembic import command

from tests.integration.conftest import alembic_config

Conn = psycopg.Connection[dict[str, Any]]


def test_all_tables_exist(db: Conn) -> None:
    rows = db.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
    assert {r["tablename"] for r in rows} == {
        "modules",
        "kb_documents",
        "kb_chunks",
        "kb_images",
        "kb_chunk_images",
        "kb_document_links",
        "sync_state",
        "ingestion_runs",
        "ingestion_items",
        "alembic_version",
    }


def test_kb_chunks_columns(db: Conn) -> None:
    rows = db.execute(
        "SELECT attname, format_type(atttypid, atttypmod) AS t, attgenerated "
        "FROM pg_attribute WHERE attrelid = 'kb_chunks'::regclass "
        "AND attnum > 0 AND NOT attisdropped"
    ).fetchall()
    assert {r["attname"]: r["t"] for r in rows} == {
        "id": "uuid",
        "document_id": "uuid",
        "chunk_index": "integer",
        "chunk_type": "text",
        "heading_path": "text",
        "section_number": "text",
        "page_from": "integer",
        "page_to": "integer",
        "embed_text": "text",
        "content": "text",
        "module_code": "text",
        "company_id": "bigint",
        "closed_at": "date",
        "is_active": "boolean",
        "embedding": "vector(1024)",
        "embedding_model": "text",
        "tsv": "tsvector",
        "metadata": "jsonb",
    }
    assert {r["attname"]: r["attgenerated"] for r in rows}["tsv"] == "s"


def test_indexes(db: Conn) -> None:
    rows = db.execute("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")
    defs = {r["indexname"]: r["indexdef"] for r in rows.fetchall()}
    assert "USING hnsw" in defs["kb_chunks_embedding"]
    assert "vector_cosine_ops" in defs["kb_chunks_embedding"]
    assert "USING gin" in defs["kb_chunks_tsv"]
    assert "WHERE is_active" in defs["kb_chunks_filter"]
    assert "UNIQUE" in defs["kb_documents_one_active"]
    assert "WHERE (status = 'active'::text)" in defs["kb_documents_one_active"]


def test_extensions(db: Conn) -> None:
    rows = db.execute("SELECT extname, extversion FROM pg_extension").fetchall()
    ext = {r["extname"]: r["extversion"] for r in rows}
    assert tuple(int(p) for p in ext["vector"].split(".")) >= (0, 8, 0)
    assert "pgcrypto" in ext


def test_modules_seeded(db: Conn) -> None:
    rows = db.execute("SELECT code, name FROM modules").fetchall()
    assert rows == [{"code": "ABS", "name": "Absence"}]


def _insert(db: Conn, version: int, status: str) -> None:
    db.execute(
        "INSERT INTO kb_documents (source_type, source_id, version, title, content_hash, status) "
        "VALUES ('ticket', '123', %s, 'T', %s, %s)",
        (version, f"h{version}", status),
    )


def test_one_active_document_per_source(db: Conn) -> None:
    db.execute(
        "INSERT INTO kb_documents (source_type, source_id, version, title, content_hash) "
        "VALUES ('ticket', '123', 1, 'T', 'h1')"
    )
    with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
        db.execute(
            "INSERT INTO kb_documents (source_type, source_id, version, title, content_hash) "
            "VALUES ('ticket', '123', 2, 'T', 'h2')"
        )
    db.execute("UPDATE kb_documents SET status = 'inactive' WHERE source_id = '123'")
    _insert(db, 2, "active")


def test_status_check(db: Conn) -> None:
    with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
        _insert(db, 1, "bogus")


def test_embedding_round_trip(db: Conn) -> None:
    doc = db.execute(
        "INSERT INTO kb_documents (source_type, source_id, version, title, content_hash) "
        "VALUES ('guide', 'g1', 1, 'Guide', 'gh') RETURNING id"
    ).fetchone()
    assert doc is not None
    vec = numpy.arange(1024, dtype=numpy.float32) / 1024
    db.execute(
        "INSERT INTO kb_chunks (document_id, chunk_index, chunk_type, embed_text, content, "
        "embedding, embedding_model) VALUES (%s, 0, 'section', %s, %s, %s, %s)",
        (
            doc["id"],
            "Leave balance is shown on the dashboard",
            "Leave balance is shown on the dashboard",
            vec,
            "text-embedding-3-large@1024",
        ),
    )
    row = db.execute(
        "SELECT embedding, tsv @@ to_tsquery('english', 'balance') AS hit FROM kb_chunks"
    ).fetchone()
    assert row is not None
    assert numpy.allclose(row["embedding"].to_numpy(), vec)
    assert row["hit"] is True


def test_upgrade_is_idempotent(db: Conn, migrated_dsn: str) -> None:
    command.upgrade(alembic_config(migrated_dsn), "head")
    row = db.execute("SELECT version_num FROM alembic_version").fetchone()
    assert row is not None and row["version_num"] == "0001"
