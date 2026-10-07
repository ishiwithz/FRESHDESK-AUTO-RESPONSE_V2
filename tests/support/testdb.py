"""Helpers for the integration-test database."""

from collections.abc import Mapping
from urllib.parse import urlparse


def build_test_dsn(env: Mapping[str, str]) -> str:
    if env.get("TEST_DATABASE_URL"):
        return env["TEST_DATABASE_URL"]
    port = env.get("POSTGRES_PORT") or "5432"
    return f"postgresql://kb:{env['POSTGRES_PASSWORD']}@127.0.0.1:{port}/kb_test"


def require_test_db_name(dsn: str) -> str:
    name = urlparse(dsn).path.lstrip("/")
    if not name.endswith("_test"):
        raise ValueError(f"Refusing to use database {name!r}: name must end with _test")
    return name
