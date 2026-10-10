"""Database store: ingestion runs, documents, chunks and version swaps.

Services open connections with `connect(autocommit=True)`: every store call is then atomic
and immediately durable; to group several calls into one unit of work, wrap them in
`with conn.transaction():`. On a non-autocommit connection the caller must commit.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal
from uuid import UUID

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

type RunStatus = Literal["running", "succeeded", "failed"]
type ItemOutcome = Literal["indexed", "unchanged", "skipped", "held", "inactivated", "failed"]

type StatusReason = Literal[
    "reopened",
    "merged",
    "spam",
    "deleted",
    "age_limit",
    "not_useful",
    "leak_check",
    "superseded",
    "file_removed",
]

type Conn = psycopg.Connection[dict[str, Any]]


@dataclass(frozen=True)
class NewDocument:
    source_type: Literal["guide", "ticket"]
    source_id: str
    title: str
    content_hash: str
    module_code: str | None = None
    company_id: int | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class NewChunk:
    chunk_index: int
    chunk_type: Literal["section", "error_messages", "table_rows", "ticket"]
    embed_text: str
    content: str
    embedding: Sequence[float]
    heading_path: str | None = None
    section_number: str | None = None
    page_from: int | None = None
    page_to: int | None = None
    module_code: str | None = None
    company_id: int | None = None
    closed_at: date | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActiveDocument:
    id: UUID
    version: int
    content_hash: str


def start_run(
    conn: Conn,
    service: Literal["guide", "ticket"],
    mode: Literal["scan", "daily", "day", "cleanup", "backfill"],
) -> int:
    row = conn.execute(
        "INSERT INTO ingestion_runs (service, mode) VALUES (%s, %s) RETURNING id",
        (service, mode),
    ).fetchone()
    assert row is not None
    return int(row["id"])


def finish_run(
    conn: Conn,
    run_id: int,
    status: Literal["succeeded", "failed"],
    stats: Mapping[str, Any],
    error: str | None = None,
) -> None:
    conn.execute(
        "UPDATE ingestion_runs SET status = %s, stats = %s, error = %s, finished_at = now() "
        "WHERE id = %s",
        (status, Jsonb(dict(stats)), error, run_id),
    )


def record_item(
    conn: Conn,
    run_id: int,
    source_type: Literal["guide", "ticket"],
    source_id: str,
    outcome: ItemOutcome,
    detail: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO ingestion_items (run_id, source_type, source_id, outcome, detail) "
        "VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (run_id, source_type, source_id) "
        "DO UPDATE SET outcome = EXCLUDED.outcome, detail = EXCLUDED.detail",
        (run_id, source_type, source_id, outcome, detail),
    )


def upsert_module(conn: Conn, code: str, name: str, *, overwrite_name: bool) -> None:
    """Insert the module if missing; rename it only when `overwrite_name` (base guides)."""
    on_conflict = "DO UPDATE SET name = EXCLUDED.name" if overwrite_name else "DO NOTHING"
    conn.execute(
        "INSERT INTO modules (code, name) VALUES (%s, %s) ON CONFLICT (code) " + on_conflict,
        (code, name),
    )


def get_active(conn: Conn, source_type: str, source_id: str) -> ActiveDocument | None:
    row = conn.execute(
        "SELECT id, version, content_hash FROM kb_documents "
        "WHERE source_type = %s AND source_id = %s AND status = 'active'",
        (source_type, source_id),
    ).fetchone()
    if row is None:
        return None
    return ActiveDocument(row["id"], row["version"], row["content_hash"])


def _lock_source(conn: Conn, source_type: str, source_id: str) -> None:
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s || ':' || %s))", (source_type, source_id)
    )


def _insert_document(
    conn: Conn,
    doc: NewDocument,
    status: Literal["inactive", "skipped", "held"],
    reason: StatusReason | None,
) -> UUID:
    row = conn.execute(
        "INSERT INTO kb_documents (source_type, source_id, version, title, module_code, "
        "company_id, content_hash, status, status_reason, metadata) "
        "VALUES (%s, %s, (SELECT coalesce(max(version), 0) + 1 FROM kb_documents "
        "WHERE source_type = %s AND source_id = %s), %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            doc.source_type,
            doc.source_id,
            doc.source_type,
            doc.source_id,
            doc.title,
            doc.module_code,
            doc.company_id,
            doc.content_hash,
            status,
            reason,
            Jsonb(dict(doc.metadata)),
        ),
    ).fetchone()
    assert row is not None
    return UUID(str(row["id"]))


def _insert_chunk(conn: Conn, doc_id: UUID, chunk: NewChunk, embedding_model: str) -> None:
    conn.execute(
        "INSERT INTO kb_chunks (document_id, chunk_index, chunk_type, heading_path, "
        "section_number, page_from, page_to, embed_text, content, module_code, company_id, "
        "closed_at, is_active, embedding, embedding_model, metadata) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false, %s, %s, %s)",
        (
            doc_id,
            chunk.chunk_index,
            chunk.chunk_type,
            chunk.heading_path,
            chunk.section_number,
            chunk.page_from,
            chunk.page_to,
            chunk.embed_text,
            chunk.content,
            chunk.module_code,
            chunk.company_id,
            chunk.closed_at,
            np.asarray(chunk.embedding, dtype=np.float32),
            embedding_model,
            Jsonb(dict(chunk.metadata)),
        ),
    )


def _deactivate_active(conn: Conn, source_type: str, source_id: str, reason: StatusReason) -> bool:
    rows = conn.execute(
        "UPDATE kb_documents SET status = 'inactive', status_reason = %s, updated_at = now() "
        "WHERE source_type = %s AND source_id = %s AND status = 'active' RETURNING id",
        (reason, source_type, source_id),
    ).fetchall()
    for row in rows:
        conn.execute("UPDATE kb_chunks SET is_active = false WHERE document_id = %s", (row["id"],))
    return bool(rows)


def publish_version(
    conn: Conn, doc: NewDocument, chunks: Sequence[NewChunk], embedding_model: str
) -> UUID:
    with conn.transaction():
        _lock_source(conn, doc.source_type, doc.source_id)
        new_id = _insert_document(conn, doc, "inactive", None)
        for chunk in chunks:
            _insert_chunk(conn, new_id, chunk, embedding_model)
        _deactivate_active(conn, doc.source_type, doc.source_id, "superseded")
        conn.execute(
            "UPDATE kb_documents SET status = 'active', status_reason = NULL, updated_at = now() "
            "WHERE id = %s",
            (new_id,),
        )
        conn.execute("UPDATE kb_chunks SET is_active = true WHERE document_id = %s", (new_id,))
    return new_id


def record_non_indexed(
    conn: Conn, doc: NewDocument, status: Literal["skipped", "held"], reason: StatusReason
) -> UUID:
    with conn.transaction():
        _lock_source(conn, doc.source_type, doc.source_id)
        return _insert_document(conn, doc, status, reason)


def inactivate(conn: Conn, source_type: str, source_id: str, reason: StatusReason) -> bool:
    with conn.transaction():
        _lock_source(conn, source_type, source_id)
        return _deactivate_active(conn, source_type, source_id, reason)
