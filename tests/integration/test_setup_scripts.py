"""The scripts/ SQL builds the same empty schema as Alembic migration 0001."""

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest
from psycopg import sql

from tests.support.testdb import require_test_db_name

REPO = Path(__file__).resolve().parents[2]
SCRIPT_DB = "kb_scripts_test"


def swap_database(dsn: str, name: str) -> str:
    return urlunparse(urlparse(dsn)._replace(path=f"/{name}"))


@pytest.fixture
def scripts_dsn(migrated_dsn: str) -> Iterator[str]:
    dsn = swap_database(migrated_dsn, SCRIPT_DB)
    name = require_test_db_name(dsn)
    admin_dsn = swap_database(migrated_dsn, "postgres")
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield dsn
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


def columns(dsn: str) -> set[tuple[str, str, str]]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public'"
        ).fetchall()
    return {(str(r[0]), str(r[1]), str(r[2])) for r in rows}


def indexes(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
        ).fetchall()
    return {str(r[0]) for r in rows}


def test_scripts_build_the_same_schema_as_alembic(migrated_dsn: str, scripts_dsn: str) -> None:
    with psycopg.connect(scripts_dsn, autocommit=True) as conn:
        conn.execute((REPO / "scripts" / "02_extensions.sql").read_text(encoding="utf-8"))
        conn.execute((REPO / "scripts" / "03_schema.sql").read_text(encoding="utf-8"))

    assert columns(scripts_dsn) == columns(migrated_dsn)
    assert indexes(scripts_dsn) == indexes(migrated_dsn)

    with psycopg.connect(scripts_dsn) as conn:
        versions = conn.execute("SELECT version_num FROM alembic_version").fetchall()
        assert versions == [("0001",)]
        assert conn.execute("SELECT count(*) FROM modules").fetchone() == (0,)
