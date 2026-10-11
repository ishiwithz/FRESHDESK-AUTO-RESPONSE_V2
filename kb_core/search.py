"""Hybrid search over the knowledge base (spec section 8).

Pipeline: mask -> embed -> per-source vector + full-text candidates -> reciprocal
rank fusion -> hits with their images. Read-only: this module never writes or deletes.
"""

import re
import string
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Literal
from uuid import UUID

import numpy as np
import psycopg

from kb_core.ai import AIClient, get_ai_client
from kb_core.config import Settings, get_settings
from kb_core.db import connect
from kb_core.masking import Masker, get_masker
from kb_core.masking.engine import PLACEHOLDER_RE
from kb_core.text import normalise_typography

RRF_K = 60
CANDIDATES = 30
MIN_RESULTS = 3
MAX_LINKED = 2
MAX_BOOSTED = 2
MIN_MESSAGE_WORDS = 3

type Via = Literal["hybrid", "error_message", "linked"]
type Conn = psycopg.Connection[dict[str, Any]]


@dataclass(frozen=True)
class ImageRef:
    """An image linked to a chunk; `file_path` is `<hash>.png`, relative to IMAGES_DIR."""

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
SELECT id FROM c ORDER BY distance + 0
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


_LOOSE_DASH = re.compile(r"(?<!\w)-+|-+(?!\w)")


def clean_fts_text(text: str) -> str:
    """Make ticket text safe for websearch_to_tsquery (full-text input only).

    Placeholders such as `<PERSON_1>` go: they stand for personal values and match no guide text.
    Dashes outside words would be read as NOT and double quotes as phrases; neither is
    meant in ticket text, so dashes become spaces and quotes go. Hyphens inside words stay.
    """
    return _LOOSE_DASH.sub(" ", PLACEHOLDER_RE.sub(" ", text).replace('"', ""))


_TSQUERY_SQL = "SELECT replace(websearch_to_tsquery('english', %(t)s)::text, ' & ', ' | ') AS q"


def fts_query_text(conn: Conn, text: str) -> str:
    """The OR-ed tsquery text that full-text search would run for this ticket text."""
    row = conn.execute(_TSQUERY_SQL, {"t": clean_fts_text(text)}).fetchone()
    return str(row["q"])  # type: ignore[index]


def _fts_ids(conn: Conn, where: str, text: str, params: dict[str, Any]) -> list[UUID]:
    text = clean_fts_text(text)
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


_EDGE_CHARS = (
    string.punctuation
    + string.whitespace
    + "".join(map(chr, (0x2018, 0x2019, 0x201C, 0x201D, 0xAB, 0xBB)))
)


def normalise(text: str) -> str:
    """Straighten typography, lower-case, collapse whitespace, strip edge punctuation per line."""
    lines = (
        re.sub(r"\s+", " ", ln).strip(_EDGE_CHARS)
        for ln in normalise_typography(text).lower().splitlines()
    )
    return "\n".join(ln for ln in lines if ln)


def matching_message_lines(chunk_content: str, ticket_text: str) -> list[str]:
    """Lines of an error-messages chunk (>= 3 words) found in the ticket, longest first."""
    haystack = re.sub(r"\s+", " ", normalise(ticket_text))
    found = [
        ln
        for ln in dict.fromkeys(normalise(chunk_content).splitlines())
        if len(ln.split()) >= MIN_MESSAGE_WORDS
        and re.search(rf"(?<!\w){re.escape(ln)}(?!\w)", haystack)
    ]
    return sorted(found, key=len, reverse=True)


_ERROR_CHUNKS_SQL = (
    "SELECT c.id, c.content FROM kb_chunks c WHERE c.is_active AND c.chunk_type = 'error_messages'"
)

_LINKED_SQL = """
SELECT id FROM (
SELECT DISTINCT ON (t.id) c.id, c.dist
FROM kb_document_links l
JOIN kb_documents t ON t.source_type = 'guide' AND t.status = 'active'
     AND starts_with(t.source_id, l.target_code || '-')
JOIN LATERAL (
  SELECT c.id, c.embedding <=> %(q)s AS dist FROM kb_chunks c
  WHERE c.document_id = t.id AND c.is_active AND c.chunk_type <> 'ticket'
    AND NOT (c.id = ANY(%(exclude)s))
  ORDER BY (c.embedding <=> %(q)s) + 0 LIMIT 1
) c ON true
WHERE l.from_document = ANY(%(docs)s) AND NOT (t.id = ANY(%(docs)s))
ORDER BY t.id
) nearest ORDER BY dist, id
"""


def _fused(
    conn: Conn, where: str, qvec: Any, text: str, params: dict[str, Any], module: str | None
) -> list[tuple[UUID, float]]:
    """Fused ranking for one source; widens to all modules when the module has < 3 chunks."""
    if module:
        scoped = _candidates(
            conn,
            where + " AND c.module_code = %(module)s",
            qvec,
            text,
            {**params, "module": module},
        )
        fused = rrf(scoped)
        if len(fused) >= MIN_RESULTS:
            return fused
    return rrf(_candidates(conn, where, qvec, text, params))


def _ticket_fused(
    conn: Conn,
    qvec: Any,
    text: str,
    years: int,
    module: str | None,
    scope: str,
    company_id: int | None,
) -> list[tuple[UUID, float]]:
    params: dict[str, Any] = {"years": years}
    if scope == "all" or (scope == "same_company_first" and company_id is None):
        return _fused(conn, _TICKET_FILTER, qvec, text, params, module)
    if company_id is None:
        return []
    own = _fused(
        conn,
        _TICKET_FILTER + " AND c.company_id = %(company)s",
        qvec,
        text,
        {**params, "company": company_id},
        module,
    )
    if scope == "same_company":
        return own
    seen = {cid for cid, _ in own}
    others = _fused(
        conn,
        _TICKET_FILTER + " AND c.company_id IS DISTINCT FROM %(company)s",
        qvec,
        text,
        {**params, "company": company_id},
        module,
    )
    rest = [r for r in others if r[0] not in seen]
    return own + rest


def _guide_order(
    conn: Conn, hybrid: list[tuple[UUID, float]], text: str, k: int
) -> list[tuple[UUID, float, Via]]:
    scores = dict(hybrid)
    boosted: list[tuple[int, float, UUID]] = []
    for r in conn.execute(_ERROR_CHUNKS_SQL):
        lines = matching_message_lines(r["content"], text)
        if lines:
            boosted.append((sum(len(ln) for ln in lines), scores.get(r["id"], 0.0), r["id"]))
    boosted.sort(key=lambda b: (-b[0], -b[1], b[2]))
    boosted = boosted[:MAX_BOOSTED]
    out: list[tuple[UUID, float, Via]] = [
        (cid, scores.get(cid, 0.0), "error_message") for _, _, cid in boosted
    ]
    taken = {cid for cid, _, _ in out}
    out += [(cid, sc, "hybrid") for cid, sc in hybrid if cid not in taken]
    return out[:k]


def _linked_ids(conn: Conn, qvec: Any, hits: list[Hit]) -> list[UUID]:
    if not hits:
        return []
    params = {
        "docs": list({h.document_id for h in hits}),
        "q": qvec,
        "exclude": [h.chunk_id for h in hits],
    }
    return [r["id"] for r in conn.execute(_LINKED_SQL, params)][:MAX_LINKED]


def _run(
    conn: Conn,
    qvec: Any,
    text: str,
    k_guides: int,
    k_tickets: int,
    years: int,
    module: str | None = None,
    scope: str = "all",
    company_id: int | None = None,
) -> SearchResult:
    with conn.transaction():
        conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
        hybrid = _fused(conn, _GUIDE_FILTER, qvec, text, {}, module)
        order = _guide_order(conn, hybrid, text, k_guides)
        vias = {cid: via for cid, _, via in order}
        guides = _load_hits(conn, [(cid, sc) for cid, sc, _ in order])
        guides = [replace(h, via=vias[h.chunk_id]) for h in guides]
        linked = _load_hits(conn, [(cid, 0.0) for cid in _linked_ids(conn, qvec, guides)])
        guides += [replace(h, via="linked") for h in linked]
        ticket_rank = _ticket_fused(conn, qvec, text, years, module, scope, company_id)
        tickets = _load_hits(conn, ticket_rank[:k_tickets])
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
    """Search guides and past tickets for text from a new ticket.

    The text is masked before it reaches the AI client or the database (hard rule 2). Without a
    `masker` the real one is used: its allow-list holds the terms of the guides in `conn`, and the
    company's client patterns apply.
    """
    if not ticket_text.strip():
        return SearchResult([], [])
    cfg = settings or get_settings()
    own = conn is None
    db = conn if conn is not None else connect()
    try:
        active = masker or get_masker(db, settings=cfg).session(company_id=company_id)
        masked = active.mask(ticket_text)
        client = ai or get_ai_client(cfg)
        qvec = np.asarray(client.embed_masked([masked])[0], dtype=np.float32)
        module = module_code.strip().upper() if module_code else None
        return _run(
            db,
            qvec,
            masked.text,
            k_guides,
            k_tickets,
            cfg.ticket_max_age_years,
            module or None,
            cfg.ticket_kb_scope,
            company_id,
        )
    finally:
        if own:
            db.close()
