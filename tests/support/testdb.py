"""Helpers for the integration-test database.

The throwaway test database is Docker's Postgres on 127.0.0.1:5433 (decision 14). Port 5432 on
this machine is the real knowledge base (decision 36), so the tests never fall back to it: the
default port is 5433 and `refuse_machine_database` stops a run aimed at a local port 5432 unless
`CI=true` (a CI runner's own throwaway service).
"""

from collections.abc import Mapping
from urllib.parse import urlparse

TEST_DB_PORT = "5433"
MACHINE_DB_PORT = 5432
_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})


def build_test_dsn(env: Mapping[str, str]) -> str:
    if env.get("TEST_DATABASE_URL"):
        return env["TEST_DATABASE_URL"]
    port = env.get("POSTGRES_PORT") or TEST_DB_PORT
    return f"postgresql://kb:{env['POSTGRES_PASSWORD']}@127.0.0.1:{port}/kb_test"


def require_test_db_name(dsn: str) -> str:
    name = urlparse(dsn).path.lstrip("/")
    if not name.endswith("_test"):
        raise ValueError(f"Refusing to use database {name!r}: name must end with _test")
    return name


def refuse_machine_database(dsn: str, env: Mapping[str, str]) -> None:
    """Raise when `dsn` points at this machine's port 5432 (the real knowledge base).

    A DSN without a host or port means localhost:5432 to libpq, so it is refused too. Only
    `CI=true` lets a run use a local 5432, where a CI runner's Postgres service is throwaway.
    """
    if env.get("CI", "").strip().lower() == "true":
        return
    parsed = urlparse(dsn)
    host = (parsed.hostname or "").lower()
    if host in _LOCAL_HOSTS and (parsed.port or MACHINE_DB_PORT) == MACHINE_DB_PORT:
        raise ValueError(
            "Refusing to run the integration tests against localhost:5432, the machine's "
            "PostgreSQL (the real knowledge base). The test database is Docker's Postgres on "
            "127.0.0.1:5433: set POSTGRES_PORT=5433 (or TEST_DATABASE_URL) and run "
            "`docker compose up -d postgres`."
        )
