"""Hybrid search over the knowledge base (spec section 8).

Pipeline: mask -> embed -> per-source vector + full-text candidates -> reciprocal
rank fusion -> hits with their images. Read-only: this module never writes or deletes.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID

import numpy as np
import psycopg

from kb_core.ai import AIClient, get_ai_client
from kb_core.config import Settings, get_settings
from kb_core.db import connect
from kb_core.masking import Masker, default_masker

RRF_K = 60
CANDIDATES = 30
MIN_RESULTS = 3

type Conn = psycopg.Connection[dict[str, Any]]


@dataclass(frozen=True)
class ImageRef:
    image_hash: str
    kind: str
    file_path: str
    position: int


@dataclass(frozen=True)
class Hit:
    chunk_id: UUID
    document_id: UUID
    source_id: str
    title: str
    heading_path: str | None
    chunk_type: str
    content: str
    score: float
    images: tuple[ImageRef, ...]
    closed_at: date | None
    company_id: int | None
    via: Literal["hybrid", "error_message", "linked"] = "hybrid"


@dataclass(frozen=True)
class SearchResult:
    guides: list[Hit]
    tickets: list[Hit]


def rrf(ranked: Sequence[Sequence[UUID]], k: int = RRF_K) -> list[tuple[UUID, float]]:
    """Reciprocal rank fusion; ties keep first-appearance order."""
    scores: dict[UUID, float] = {}
    for ranking in ranked:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: -kv[1])  # sort is stable


_GUIDE_FILTER = "c.is_active AND c.chunk_type <> 'ticket'"
_TICKET_FILTER = (
    "c.is_active AND c.chunk_type = 'ticket' "
    "AND c.closed_at >= current_date - make_interval(years => %(years)s)"
)

_VECTOR_SQL = """
WITH c AS MATERIALIZED (
  SELECT c.id, c.embedding <=> %(q)s AS distance
  FROM kb_chunks c
  WHERE {filter}
  ORDER BY distance
  LIMIT %(n)s
)
SELECT id FROM c ORDER BY distance
"""

_FTS_SQL = """
SELECT c.id
FROM kb_chunks c,
     (SELECT replace(websearch_to_tsquery('english', %(t)s)::text, ' & ', ' | ')::tsquery)
       AS q(query)
WHERE {filter} AND c.tsv @@ query
ORDER BY ts_rank_cd(c.tsv, query) DESC, c.id
LIMIT %(n)s
"""

_HAS_TERMS_SQL = "SELECT numnode(websearch_to_tsquery('english', %(t)s)) AS n"

_LOAD_SQL = """
SELECT c.id, c.document_id, d.source_id, d.title, c.heading_path, c.chunk_type,
       c.content, c.closed_at, c.company_id
FROM kb_chunks c JOIN kb_documents d ON d.id = c.document_id
WHERE c.id = ANY(%(ids)s)
"""

_IMAGES_SQL = """
SELECT ci.chunk_id, i.image_hash, i.kind, i.file_path, ci.position
FROM kb_chunk_images ci JOIN kb_images i ON i.image_hash = ci.image_hash
WHERE ci.chunk_id = ANY(%(ids)s)
ORDER BY ci.chunk_id, ci.position
"""


def _candidates(
    conn: Conn, where: str, qvec: Any, text: str, params: dict[str, Any]
) -> list[list[UUID]]:
    base = {**params, "q": qvec, "t": text, "n": CANDIDATES}
    lists = [[r["id"] for r in conn.execute(_VECTOR_SQL.format(filter=where), base)]]
    lists.append(_fts_ids(conn, where, text, base))
    return lists


_NEGATION = re.compile(r"(?<!\S)-+(?=\S)")


def _fts_ids(conn: Conn, where: str, text: str, params: dict[str, Any]) -> list[UUID]:
    # websearch_to_tsquery reads a leading '-' as NOT; ticket text like "leave -2 days"
    # is not a negation, so drop it (hyphens inside words stay).
    text = _NEGATION.sub("", text)
    params = {**params, "t": text}
    if conn.execute(_HAS_TERMS_SQL, {"t": text}).fetchone()["n"] > 0:  # type: ignore[index]
        return [r["id"] for r in conn.execute(_FTS_SQL.format(filter=where), params)]
    return []


def full_text_candidates(
    conn: Conn, text: str, source: Literal["guide", "ticket"], years: int = 5
) -> list[UUID]:
    """Top full-text chunk ids for one source (OR of terms, ranked by ts_rank_cd)."""
    where = _GUIDE_FILTER if source == "guide" else _TICKET_FILTER
    return _fts_ids(conn, where, text, {"t": text, "n": CANDIDATES, "years": years})


def _load_hits(conn: Conn, fused: list[tuple[UUID, float]]) -> list[Hit]:
    if not fused:
        return []
    ids = [cid for cid, _ in fused]
    rows = {r["id"]: r for r in conn.execute(_LOAD_SQL, {"ids": ids})}
    images: dict[UUID, list[ImageRef]] = {}
    for r in conn.execute(_IMAGES_SQL, {"ids": ids}):
        images.setdefault(r["chunk_id"], []).append(
            ImageRef(r["image_hash"], r["kind"], r["file_path"], r["position"])
        )
    hits: list[Hit] = []
    for cid, score in fused:
        r = rows[cid]
        hits.append(
            Hit(
                chunk_id=cid,
                document_id=r["document_id"],
                source_id=r["source_id"],
                title=r["title"],
                heading_path=r["heading_path"],
                chunk_type=r["chunk_type"],
                content=r["content"],
                score=score,
                images=tuple(images.get(cid, ())),
                closed_at=r["closed_at"],
                company_id=r["company_id"],
            )
        )
    return hits


def _run(
    conn: Conn, qvec: Any, text: str, k_guides: int, k_tickets: int, years: int
) -> SearchResult:
    with conn.transaction():
        conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        guide_lists = _candidates(conn, _GUIDE_FILTER, qvec, text, {})
        ticket_lists = _candidates(conn, _TICKET_FILTER, qvec, text, {"years": years})
        guides = _load_hits(conn, rrf(guide_lists)[:k_guides])
        tickets = _load_hits(conn, rrf(ticket_lists)[:k_tickets])
    return SearchResult(guides, tickets)


def search(
    ticket_text: str,
    company_id: int | None,
    module_code: str | None,
    k_guides: int = 5,
    k_tickets: int = 5,
    *,
    conn: Conn | None = None,
    ai: AIClient | None = None,
    masker: Masker | None = None,
    settings: Settings | None = None,
) -> SearchResult:
    """Search guides and past tickets for text from a new ticket."""
    if not ticket_text.strip():
        return SearchResult([], [])
    cfg = settings or get_settings()
    masked = (masker or default_masker()).mask(ticket_text)
    client = ai or get_ai_client(cfg)
    qvec = np.asarray(client.embed_masked([masked])[0], dtype=np.float32)
    own = conn is None
    db = conn if conn is not None else connect()
    try:
        return _run(db, qvec, masked.text, k_guides, k_tickets, cfg.ticket_max_age_years)
    finally:
        if own:
            db.close()
