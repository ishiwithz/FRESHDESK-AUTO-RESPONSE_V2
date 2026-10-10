from datetime import date
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from kb_core.store import finish_run, record_item, start_run


def test_run_lifecycle(db: psycopg.Connection[dict[str, Any]]) -> None:
    run_id = start_run(db, "guide", "scan")
    row = db.execute("SELECT * FROM ingestion_runs WHERE id = %s", (run_id,)).fetchone()
    assert row is not None
    assert row["status"] == "running"
    assert row["finished_at"] is None
    finish_run(db, run_id, "succeeded", {"indexed": 3})
    row = db.execute("SELECT * FROM ingestion_runs WHERE id = %s", (run_id,)).fetchone()
    assert row is not None
    assert row["status"] == "succeeded"
    assert row["stats"] == {"indexed": 3}
    assert row["finished_at"] is not None


def test_failed_run_keeps_error(db: psycopg.Connection[dict[str, Any]]) -> None:
    run_id = start_run(db, "ticket", "daily")
    finish_run(db, run_id, "failed", {}, "boom")
    row = db.execute("SELECT * FROM ingestion_runs WHERE id = %s", (run_id,)).fetchone()
    assert row is not None
    assert row["status"] == "failed"
    assert row["error"] == "boom"


def test_record_item_upserts(db: psycopg.Connection[dict[str, Any]]) -> None:
    run_id = start_run(db, "ticket", "day")
    record_item(db, run_id, "ticket", "123", "failed", "timeout")
    record_item(db, run_id, "ticket", "123", "indexed")
    rows = db.execute("SELECT * FROM ingestion_items WHERE run_id = %s", (run_id,)).fetchall()
    assert len(rows) == 1
    assert rows[0]["outcome"] == "indexed"
    assert rows[0]["detail"] is None


def test_finish_unknown_run_raises(db: psycopg.Connection[dict[str, Any]]) -> None:
    with pytest.raises(LookupError, match="no ingestion run with id -1"):
        finish_run(db, -1, "succeeded", {})


def test_finish_run_stores_values_json_cannot_hold_as_text(
    db: psycopg.Connection[dict[str, Any]],
) -> None:
    run_id = start_run(db, "guide", "scan")
    finish_run(db, run_id, "succeeded", {"day": date(2026, 10, 11), "ratio": Decimal("1.5")})
    row = db.execute("SELECT stats FROM ingestion_runs WHERE id = %s", (run_id,)).fetchone()
    assert row is not None
    assert row["stats"] == {"day": "2026-10-11", "ratio": "1.5"}
