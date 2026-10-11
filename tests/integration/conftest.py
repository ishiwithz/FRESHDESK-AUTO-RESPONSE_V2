import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from psycopg import sql

from kb_core.db import connect, sqlalchemy_url
from tests.support.testdb import build_test_dsn, refuse_machine_database, require_test_db_name

REPO = Path(__file__).resolve().parents[2]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """`slow` tests (all real guides, several minutes) run only when a `-m` expression is given,
    e.g. `pytest -m realguides tests/integration`; a plain integration run skips them."""
    if config.getoption("markexpr"):
        return
    skip = pytest.mark.skip(reason="slow: run with -m realguides (or -m slow)")
    for item in items:
        if item.get_closest_marker("slow") is not None:
            item.add_marker(skip)


def alembic_config(dsn: str) -> Config:
    cfg = Config(str(REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "migrations"))
    cfg.set_main_option("sqlalchemy.url", sqlalchemy_url(dsn).replace("%", "%%"))
    cfg.attributes["configure_logging"] = False
    return cfg


@pytest.fixture(scope="session")
def migrated_dsn() -> str:
    raw = {**dotenv_values(REPO / ".env"), **os.environ}
    env = {k: v for k, v in raw.items() if v is not None}
    dsn = build_test_dsn(env)
    name = require_test_db_name(dsn)
    try:
        refuse_machine_database(dsn, env)
    except ValueError as exc:
        pytest.fail(str(exc))
    parsed = urlparse(dsn)
    admin_dsn = urlunparse(parsed._replace(path="/postgres"))
    try:
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    except psycopg.OperationalError:
        pytest.fail(
            f"Postgres not reachable at 127.0.0.1:{parsed.port} "
            "- run: docker compose up -d postgres"
        )
    command.upgrade(alembic_config(dsn), "head")
    return dsn


@pytest.fixture
def db(migrated_dsn: str) -> Iterator[psycopg.Connection[dict[str, Any]]]:
    conn = connect(migrated_dsn)
    try:
        with conn.transaction(force_rollback=True):
            yield conn
    finally:
        conn.close()
