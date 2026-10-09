import json
import os
import subprocess
import sys

from tests.integration.conftest import REPO


def test_alembic_cli_logs_progress(migrated_dsn: str) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(REPO / "alembic.ini"), "upgrade", "head"],
        cwd=REPO,
        env={**os.environ, "DATABASE_URL": migrated_dsn},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    msgs = [json.loads(x)["msg"] for x in proc.stdout.splitlines() if x.startswith("{")]
    assert any("Context impl PostgresqlImpl" in m for m in msgs), proc.stdout
