"""Database store: ingestion run and item logging.

Functions never commit; callers own the transaction.
"""

from collections.abc import Mapping
from typing import Any, Literal

import psycopg
from psycopg.types.json import Jsonb

type RunStatus = Literal["running", "succeeded", "failed"]
type ItemOutcome = Literal["indexed", "unchanged", "skipped", "held", "inactivated", "failed"]

type Conn = psycopg.Connection[dict[str, Any]]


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
