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
from tests.support.testdb import build_test_dsn, require_test_db_name

REPO = Path(__file__).resolve().parents[2]


def alembic_config(dsn: str) -> Config:
    cfg = Config(str(REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "migrations"))
    cfg.set_main_option("sqlalchemy.url", sqlalchemy_url(dsn).replace("%", "%%"))
    cfg.attributes["configure_logging"] = False
    return cfg


@pytest.fixture(scope="session")
def migrated_dsn() -> str:
    env = {**dotenv_values(REPO / ".env"), **os.environ}
    dsn = build_test_dsn({k: v for k, v in env.items() if v is not None})
    name = require_test_db_name(dsn)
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
