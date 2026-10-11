"""Database store: ingestion runs, documents, chunks and version swaps.

Services open connections with `connect(autocommit=True)`: every store call is then atomic
and immediately durable; to group several calls into one unit of work, wrap them in
`with conn.transaction():`. On a non-autocommit connection the caller must commit.
"""

import json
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


def _json_text(value: Any) -> str:
    """JSON for a `jsonb` column; values JSON cannot hold (dates, decimals) become strings."""
    return json.dumps(value, default=str)


def finish_run(
    conn: Conn,
    run_id: int,
    status: Literal["succeeded", "failed"],
    stats: Mapping[str, Any],
    error: str | None = None,
) -> None:
    """Close the run; raises LookupError when no run has this id."""
    cursor = conn.execute(
        "UPDATE ingestion_runs SET status = %s, stats = %s, error = %s, finished_at = now() "
        "WHERE id = %s",
        (status, Jsonb(dict(stats), dumps=_json_text), error, run_id),
    )
    if cursor.rowcount != 1:
        raise LookupError(f"no ingestion run with id {run_id}")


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


def active_embedding_models(conn: Conn, source_type: str, source_id: str) -> set[str]:
    """The embedding models of the active version's chunks (empty without an active version)."""
    rows = conn.execute(
        "SELECT DISTINCT c.embedding_model FROM kb_chunks c "
        "JOIN kb_documents d ON d.id = c.document_id "
        "WHERE d.source_type = %s AND d.source_id = %s AND d.status = 'active'",
        (source_type, source_id),
    ).fetchall()
    return {row["embedding_model"] for row in rows}


def active_source_ids(conn: Conn, source_type: str) -> set[str]:
    rows = conn.execute(
        "SELECT source_id FROM kb_documents WHERE source_type = %s AND status = 'active'",
        (source_type,),
    ).fetchall()
    return {row["source_id"] for row in rows}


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


def _insert_chunk(conn: Conn, doc_id: UUID, chunk: NewChunk, embedding_model: str) -> UUID:
    row = conn.execute(
        "INSERT INTO kb_chunks (document_id, chunk_index, chunk_type, heading_path, "
        "section_number, page_from, page_to, embed_text, content, module_code, company_id, "
        "closed_at, is_active, embedding, embedding_model, metadata) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false, %s, %s, %s) RETURNING id",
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
    ).fetchone()
    assert row is not None
    return UUID(str(row["id"]))


def _deactivate_active(conn: Conn, source_type: str, source_id: str, reason: StatusReason) -> bool:
    rows = conn.execute(
        "UPDATE kb_documents SET status = 'inactive', status_reason = %s, updated_at = now() "
        "WHERE source_type = %s AND source_id = %s AND status = 'active' RETURNING id",
        (reason, source_type, source_id),
    ).fetchall()
    for row in rows:
        conn.execute("UPDATE kb_chunks SET is_active = false WHERE document_id = %s", (row["id"],))
    return bool(rows)


def upsert_image(
    conn: Conn,
    image_hash: str,
    kind: str,
    description: str | None,
    file_path: str,
    model: str | None,
) -> None:
    """Insert the image if missing; a cached description is never replaced, only filled in
    (a blank one counts as missing).

    `file_path` is relative to IMAGES_DIR (`<hash>.png`), never an absolute path.
    """
    conn.execute(
        "INSERT INTO kb_images (image_hash, kind, description, file_path, model) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (image_hash) DO UPDATE SET "
        "kind = EXCLUDED.kind, description = EXCLUDED.description, "
        "file_path = EXCLUDED.file_path, model = EXCLUDED.model "
        "WHERE coalesce(kb_images.description, '') !~ '[^[:space:]]' "
        "AND EXCLUDED.description IS NOT NULL",
        (image_hash, kind, description, file_path, model),
    )


def cached_image_description(conn: Conn, image_hash: str) -> str | None:
    row = conn.execute(
        "SELECT description FROM kb_images WHERE image_hash = %s", (image_hash,)
    ).fetchone()
    return None if row is None else row["description"]


def _insert_chunk_images(
    conn: Conn, chunk_ids: Mapping[int, UUID], chunk_images: Mapping[int, Sequence[tuple[str, int]]]
) -> None:
    for chunk_index, images in chunk_images.items():
        for image_hash, position in images:
            conn.execute(
                "INSERT INTO kb_chunk_images (chunk_id, image_hash, position) VALUES (%s, %s, %s)",
                (chunk_ids[chunk_index], image_hash, position),
            )


def _insert_links(conn: Conn, doc_id: UUID, links: Sequence[tuple[str, str | None]]) -> None:
    first_text: dict[str, str | None] = {}
    for target_code, link_text in links:
        first_text.setdefault(target_code, link_text)
    for target_code, link_text in first_text.items():
        conn.execute(
            "INSERT INTO kb_document_links (from_document, target_code, link_text) "
            "VALUES (%s, %s, %s)",
            (doc_id, target_code, link_text),
        )


def publish_version(
    conn: Conn,
    doc: NewDocument,
    chunks: Sequence[NewChunk],
    embedding_model: str,
    *,
    chunk_images: Mapping[int, Sequence[tuple[str, int]]] | None = None,
    links: Sequence[tuple[str, str | None]] = (),
) -> UUID:
    """Publish a new version atomically, with its chunk images and document links.

    `chunk_images` maps a chunk index to (image_hash, position) pairs; every hash must already
    be in `kb_images` or the whole publish fails and rolls back. `links` are (target_code,
    link_text) pairs; the first text per target code is kept.
    """
    with conn.transaction():
        _lock_source(conn, doc.source_type, doc.source_id)
        new_id = _insert_document(conn, doc, "inactive", None)
        chunk_ids = {c.chunk_index: _insert_chunk(conn, new_id, c, embedding_model) for c in chunks}
        _insert_chunk_images(conn, chunk_ids, chunk_images or {})
        _insert_links(conn, new_id, links)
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
