from typing import Any

import psycopg

from kb_core.store import upsert_module

type Conn = psycopg.Connection[dict[str, Any]]


def _name(db: Conn, code: str) -> str | None:
    row = db.execute("SELECT name FROM modules WHERE code = %s", (code,)).fetchone()
    return None if row is None else row["name"]


def test_upsert_inserts_a_missing_module(db: Conn) -> None:
    upsert_module(db, "ZZPAY", "Payroll", overwrite_name=False)
    assert _name(db, "ZZPAY") == "Payroll"


def test_variant_does_not_change_an_existing_name(db: Conn) -> None:
    upsert_module(db, "ZZPAY", "Payroll", overwrite_name=True)
    upsert_module(db, "ZZPAY", "Payroll - Sri Lanka", overwrite_name=False)
    assert _name(db, "ZZPAY") == "Payroll"


def test_base_guide_overwrites_the_name(db: Conn) -> None:
    upsert_module(db, "ZZPAY", "Pay", overwrite_name=False)
    upsert_module(db, "ZZPAY", "Payroll", overwrite_name=True)
    assert _name(db, "ZZPAY") == "Payroll"
