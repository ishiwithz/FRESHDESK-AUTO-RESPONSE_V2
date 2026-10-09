"""Shared search test corpus (synthetic data only)."""

from typing import Any
from uuid import UUID

import psycopg

from kb_core.store import NewChunk, NewDocument, publish_version
from tests.support.fake_ai import FakeAI

type Conn = psycopg.Connection[dict[str, Any]]

ERROR_CONTENT = (
    "Leave balance is insufficient for the selected leave type.\n"
    "From date cannot be later than To date."
)


def _chunk(
    ai: FakeAI,
    index: int,
    heading: str | None,
    content: str,
    *,
    chunk_type: Any = "section",
    module: str | None = "ABS",
    company_id: int | None = None,
    closed_at: Any = None,
) -> NewChunk:
    text = f"{heading or ''} {content}".strip()
    return NewChunk(
        index,
        chunk_type,
        text,
        content,
        ai.embed_texts([text])[0],
        heading_path=heading,
        module_code=module,
        company_id=company_id,
        closed_at=closed_at,
    )


def _chunk_ids(conn: Conn, doc_id: UUID) -> dict[int, UUID]:
    rows = conn.execute(
        "SELECT chunk_index, id FROM kb_chunks WHERE document_id = %s", (doc_id,)
    ).fetchall()
    return {r["chunk_index"]: r["id"] for r in rows}


def seed_corpus(conn: Conn, ai: FakeAI) -> dict[str, UUID]:
    model = ai.embedding_model_id
    ids: dict[str, UUID] = {}
    conn.execute(
        "INSERT INTO modules (code, name) VALUES ('PAY','Payroll'), ('SOL','Solutions') "
        "ON CONFLICT DO NOTHING"
    )

    v1 = [_chunk(ai, 0, "1 Old", "zebracorn legacy behaviour of the absence screen")]
    publish_version(
        conn,
        NewDocument("guide", "HBS-HRM-ABS-UGD.pdf", "Absence", "abs-v1", module_code="ABS"),
        v1,
        model,
    )
    abs_chunks = [
        _chunk(
            ai,
            0,
            "3.3.1 Leave Application",
            "Apply for leave by choosing the leave type and dates. The approval workflow "
            "routes the request to the manager.",
        ),
        _chunk(
            ai,
            1,
            "3.4 Leave Balance",
            "The Leave Balance screen shows remaining leave days per leave type.",
        ),
        _chunk(
            ai,
            2,
            "Appendix A > Leave Application",
            ERROR_CONTENT,
            chunk_type="error_messages",
        ),
    ]
    doc = publish_version(
        conn,
        NewDocument("guide", "HBS-HRM-ABS-UGD.pdf", "Absence", "abs-v2", module_code="ABS"),
        abs_chunks,
        model,
    )
    c = _chunk_ids(conn, doc)
    ids["leave_application"], ids["leave_balance"], ids["abs_errors"] = c[0], c[1], c[2]

    conn.execute(
        "INSERT INTO kb_document_links (from_document, target_code, link_text) "
        "VALUES (%s, 'HBS-HRM-SOL', %s)",
        (doc, "Refer to the Document HBS-HRM-SOL (Eligibility Configurator)"),
    )

    pay = publish_version(
        conn,
        NewDocument("guide", "HBS-HRM-PAY-UGD.pdf", "Payroll", "pay-v1", module_code="PAY"),
        [
            _chunk(
                ai,
                0,
                "4.2 Tax Reports",
                "Payroll tax reports summarise statutory deductions for each pay period.",
                module="PAY",
            )
        ],
        model,
    )
    ids["pay_tax"] = _chunk_ids(conn, pay)[0]

    sol = publish_version(
        conn,
        NewDocument("guide", "HBS-HRM-SOL-UGD.pdf", "Solutions", "sol-v1", module_code="SOL"),
        [
            _chunk(
                ai,
                0,
                "2.1 Eligibility Configuration",
                "Configure eligibility rules that decide who qualifies for a benefit.",
                module="SOL",
            )
        ],
        model,
    )
    ids["sol_eligibility"] = _chunk_ids(conn, sol)[0]

    d = conn.execute(
        "SELECT (current_date - make_interval(years => 5))::date - 1 AS old, "
        "(current_date - make_interval(years => 5))::date + 1 AS edge, "
        "current_date - 30 AS recent30, current_date - 10 AS recent10"
    ).fetchone()
    assert d is not None
    tickets = [
        ("T-42-recent", 42, d["recent30"], "leave balance not updated after approval"),
        ("T-7-recent", 7, d["recent10"], "leave balance wrong for casual leave"),
        ("T-42-old", 42, d["old"], "leave balance old ticket from long ago"),
        ("T-42-edge", 42, d["edge"], "leave balance edge ticket almost five years old"),
    ]
    for sid, company, closed, text in tickets:
        t = publish_version(
            conn,
            NewDocument("ticket", sid, sid, f"h-{sid}", module_code="ABS", company_id=company),
            [
                _chunk(
                    ai,
                    0,
                    None,
                    text,
                    chunk_type="ticket",
                    company_id=company,
                    closed_at=closed,
                )
            ],
            model,
        )
        ids[sid] = _chunk_ids(conn, t)[0]
    return ids
