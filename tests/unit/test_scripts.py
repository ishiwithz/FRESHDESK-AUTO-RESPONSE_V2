import importlib.util
import re
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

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


def test_role_script_reads_password_from_environment() -> None:
    assert "\\getenv kb_password KB_PASSWORD" in read("scripts/01_create_role_and_database.sql")
    ps1 = read("scripts/setup_database.ps1")
    assert "kb_password=" not in ps1
    assert "KB_PASSWORD" in ps1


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
    assert "$LASTEXITCODE" in text
    # passwords are never echoed
    assert not re.search(r"Write-(Host|Output)[^\n]*\$(kb|super)Password", text)


def test_superuser_password_is_prompted_once_and_environment_is_restored() -> None:
    text = read("scripts/setup_database.ps1")
    assert "Read-Host -AsSecureString" in text
    assert text.count("Read-Host") == 1
    finally_block = text[text.index("finally") :]
    assert "PGPASSWORD" in finally_block and "KB_PASSWORD" in finally_block


def test_schema_step_runs_in_a_single_transaction() -> None:
    text = read("scripts/setup_database.ps1")
    line = next(ln for ln in text.splitlines() if "03_schema.sql" in ln and "-f" in ln)
    assert "--single-transaction" in line


def test_readme_documents_pgvector_install_and_usage() -> None:
    text = read("scripts/README.md")
    for needle in (
        "v0.8.7",
        "nmake /F Makefile.win install",
        "PGROOT",
        "setup_database.ps1",
        "alembic upgrade head",
        "ISE",
        "ALTER ROLE kb PASSWORD",
        "log_statement",
        "--single-transaction",
    ):
        assert needle in text


POWERSHELL = shutil.which("powershell")

ENV_CASES: dict[str, tuple[bytes, str]] = {
    "plain": (b"POSTGRES_PASSWORD=abc123\n", "abc123"),
    "inline_comment": (b"POSTGRES_PASSWORD=abc123   # local only\n", "abc123"),
    "hash_inside_value": (b"POSTGRES_PASSWORD=abc#123\n", "abc#123"),
    "export_prefix": (b"export POSTGRES_PASSWORD=abc123\n", "abc123"),
    "last_duplicate_wins": (b"POSTGRES_PASSWORD=first\nPOSTGRES_PASSWORD=second\n", "second"),
    "last_duplicate_empty": (b"POSTGRES_PASSWORD=first\nPOSTGRES_PASSWORD=\n", ""),
    "quoted_with_comment": (b'POSTGRES_PASSWORD="abc 123"  # note\n', "abc 123"),
    "single_quoted": (b"POSTGRES_PASSWORD='abc123'\n", "abc123"),
    "bom_crlf_comments": (
        b"\xef\xbb\xbf# comment\r\n\r\nPOSTGRES_PASSWORD=abc123\r\nOTHER=x\r\n",
        "abc123",
    ),
    "commented_out": (b"# POSTGRES_PASSWORD=abc123\n", ""),
    "similar_key": (b"XPOSTGRES_PASSWORD=abc123\nPOSTGRES_PASSWORD_OLD=zzz\n", ""),
    "empty_value": (b"POSTGRES_PASSWORD=\n", ""),
    "no_interpolation": (b"POSTGRES_PASSWORD=ab${HOME}cd\n", "ab${HOME}cd"),
}


def _read_env_function() -> str:
    text = read("scripts/setup_database.ps1")
    match = re.search(r"^function Read-EnvValue.*?^}", text, re.S | re.M)
    assert match is not None
    return match.group(0)


@pytest.mark.skipif(POWERSHELL is None, reason="powershell.exe is not available")
def test_env_parser_matches_dotenv_rules(tmp_path: Path) -> None:
    cases = tmp_path / "cases"
    cases.mkdir()
    for name, (content, _) in ENV_CASES.items():
        (cases / f"{name}.env").write_bytes(content)
    harness = tmp_path / "harness.ps1"
    harness.write_text(
        _read_env_function()
        + "\nforeach ($f in Get-ChildItem -LiteralPath $args[0] -Filter *.env) {\n"
        + "  Write-Output ($f.BaseName + '=' + (Read-EnvValue $f.FullName 'POSTGRES_PASSWORD'))\n"
        + "}\n",
        encoding="utf-8-sig",
    )
    assert POWERSHELL is not None
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness), str(cases)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    got = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    assert got == {name: expected for name, (_, expected) in ENV_CASES.items()}


@pytest.mark.skipif(POWERSHELL is None, reason="powershell.exe is not available")
def test_default_env_file_is_found_when_run_with_file(tmp_path: Path) -> None:
    # Windows PowerShell 5.1 leaves $PSScriptRoot empty in param() defaults under -File, so the
    # .env next to scripts/ must be resolved in the script body. The bogus -PsqlPath stops the
    # script before it ever runs psql.
    repo = tmp_path / "repo"
    shutil.copytree(REPO / "scripts", repo / "scripts")
    (repo / ".env").write_text("POSTGRES_PASSWORD=abc123\n", encoding="utf-8")
    missing_psql = tmp_path / "no-psql" / "psql.exe"
    assert POWERSHELL is not None
    result = subprocess.run(
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(repo / "scripts" / "setup_database.ps1"),
            "-PsqlPath",
            str(missing_psql),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    out = norm(result.stdout + result.stderr)
    assert result.returncode == 1
    assert f"Reading POSTGRES_PASSWORD from {repo / '.env'}" in out
    assert "psql was not found" in out
