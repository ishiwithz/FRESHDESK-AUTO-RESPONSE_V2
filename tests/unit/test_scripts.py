import importlib.util
import re
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[2]


def read(relative: str) -> str:
    return (REPO / relative).read_text(encoding="utf-8")


def norm(s: str) -> str:
    return " ".join(s.split())


def strip_sql_comments(s: str) -> str:
    return re.sub(r"--[^\n]*", "", s)


def load_migration() -> ModuleType:
    path = REPO / "migrations" / "versions" / "0001_initial_schema.py"
    spec = importlib.util.spec_from_file_location("migration_0001", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = load_migration()


def test_schema_script_is_migration_0001_without_extensions() -> None:
    script = norm(strip_sql_comments(read("scripts/03_schema.sql")))
    expected = norm(
        strip_sql_comments(
            mod.SCHEMA_SQL.replace("CREATE EXTENSION IF NOT EXISTS vector;", "").replace(
                "CREATE EXTENSION IF NOT EXISTS pgcrypto;", ""
            )
        )
    )
    assert script.startswith(expected)
    assert "INSERT INTO alembic_version VALUES ('0001');" in script
    assert "INSERT INTO modules" not in script
    assert "CREATE EXTENSION" not in script


def test_role_script_uses_psql_variable_for_password() -> None:
    text = read("scripts/01_create_role_and_database.sql")
    assert ":'kb_password'" in text and "\\gexec" in text
    assert not re.search(r"PASSWORD\s+'[^']+'", text)


def test_extensions_script() -> None:
    text = read("scripts/02_extensions.sql")
    assert "CREATE EXTENSION IF NOT EXISTS vector" in text
    assert "CREATE EXTENSION IF NOT EXISTS pgcrypto" in text


def test_setup_script_stops_on_error_and_has_no_secrets() -> None:
    text = read("scripts/setup_database.ps1")
    assert "ON_ERROR_STOP=1" in text and "POSTGRES_PASSWORD" in text
    assert "pg_available_extensions" in text
    assert "to_regclass" in text


def test_setup_script_parameters_and_password_hygiene() -> None:
    text = read("scripts/setup_database.ps1")
    for param in ("$PsqlPath", "$DbHost", "$Port", "$SuperUser", "$EnvFile"):
        assert param in text
    assert r"C:\Program Files\PostgreSQL\18\bin\psql.exe" in text
    assert "$env:PGPASSWORD" in text and "Remove-Item Env:PGPASSWORD" in text
    assert "$LASTEXITCODE" in text
    # the kb password is never written to a file or echoed
    assert not re.search(r"Write-(Host|Output)[^\n]*\$kbPassword", text)


def test_readme_documents_pgvector_install_and_usage() -> None:
    text = read("scripts/README.md")
    for needle in (
        "v0.8.7",
        "nmake /F Makefile.win install",
        "PGROOT",
        "setup_database.ps1",
        "alembic upgrade head",
    ):
        assert needle in text
