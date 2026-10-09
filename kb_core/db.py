"""Database connection helpers."""

from typing import Any

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row

from kb_core.config import get_settings


def connect(
    dsn: str | None = None, *, autocommit: bool = False
) -> psycopg.Connection[dict[str, Any]]:
    """Open a connection returning dict rows, with pgvector types registered.

    Services use ``autocommit=True`` (see kb_core.store); tests and scripts that manage
    their own transaction keep the default.
    """
    conn = psycopg.connect(
        dsn or get_settings().database_url, row_factory=dict_row, autocommit=autocommit
    )
    try:
        register_vector(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def sqlalchemy_url(dsn: str) -> str:
    """Convert a libpq-style DSN to a SQLAlchemy URL for the psycopg 3 driver."""
    for prefix in ("postgresql://", "postgres://"):
        if dsn.startswith(prefix):
            return "postgresql+psycopg://" + dsn[len(prefix) :]
    if dsn.startswith("postgresql+psycopg://"):
        return dsn
    raise ValueError("Unsupported database URL scheme; expected postgresql://")
