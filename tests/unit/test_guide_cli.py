"""Guide ingestor commands and the scheduled scan job (no database, no OpenAI)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from typer.testing import CliRunner

import guide_ingestor.cli as cli
import kb_core.search as search_module
from guide_ingestor.naming import DuplicateGuideError
from guide_ingestor.scan import MassRemovalError, Rebuild, ScanSummary, UnknownModuleError
from kb_core.ai import AIRetryableError, ModelCheckError
from kb_core.config import MissingSettingError, Settings
from kb_core.masking import ClientPatternsError, MaskingUnavailableError
from kb_core.masking.masker import clear_masker_cache
from kb_core.search import Hit, SearchResult
from tests.support.fake_ai import FakeAI

runner = CliRunner()


def _refuse(*args: object, **kwargs: object) -> Any:
    raise AssertionError("must not be called")


class Connections:
    """`connect` for the CLI: records the DSN and `autocommit` of each call, returns `conn`.

    Services must connect with `autocommit=True` (decision 23): without it `publish_version`'s
    transaction is a savepoint that closing the connection rolls back with the whole load.
    """

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.calls: list[tuple[str, bool]] = []

    def __call__(self, dsn: str, *, autocommit: bool = False) -> Any:
        self.calls.append((dsn, autocommit))
        return self.conn


@pytest.fixture
def settings(tmp_path: Path, clean_env: None) -> Settings:
    (tmp_path / "guides").mkdir()
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://unused",
        guides_dir=tmp_path / "guides",
        images_dir=tmp_path / "images",
    )


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Settings:
    """CLI wired to the test settings; logging untouched; nothing real can be created."""
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda level: None)
    monkeypatch.setattr(cli, "get_ai_client", lambda s: FakeAI())
    monkeypatch.setattr(cli, "PyMuPdf4LlmParser", Mock)
    monkeypatch.setattr(cli, "connect", _refuse)
    return settings


def test_scheduler_jobs_have_misfire_and_coalesce(settings: Settings) -> None:
    jobs = cli.build_scheduler(settings).get_jobs()
    assert [job.id for job in jobs] == ["guide_scan"]
    for job in jobs:
        assert job.misfire_grace_time == 3600
        assert job.coalesce is True


def test_scheduled_scan_logs_and_survives_db_error(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refused(*args: object, **kwargs: object) -> Any:
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(cli, "connect", refused)
    [job] = cli.build_scheduler(wired).get_jobs()

    with caplog.at_level(logging.ERROR, logger="guide_ingestor.cli"):
        assert job.func(*job.args, **job.kwargs) is None

    [record] = [r for r in caplog.records if r.getMessage() == "guide scan failed"]
    assert record.exc_info is not None and record.exc_info[0] is psycopg.OperationalError


def test_scan_without_guides_folder_exits_2(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = wired.guides_dir / "nope"
    monkeypatch.setattr(
        cli, "get_settings", lambda: wired.model_copy(update={"guides_dir": missing})
    )
    monkeypatch.setattr(cli, "get_ai_client", _refuse)

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == 2
    assert f"Guides folder not found: {missing}" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(("failed", "exit_code"), [(0, 0), (2, 1)])
def test_scan_prints_the_summary(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, failed: int, exit_code: int
) -> None:
    conn = Mock()
    connections = Connections(conn)
    monkeypatch.setattr(cli, "connect", connections)
    scans = Scans(failed=failed)
    monkeypatch.setattr(cli, "run_scan", scans)

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == exit_code
    assert (
        result.stdout
        == f"indexed=3 unchanged=40 inactivated=1 skipped=2 failed={failed} run_id=7\n"
    )
    [((used_conn, used_settings, ai, _parser), options)] = scans.calls
    assert used_conn is conn and used_settings is wired and isinstance(ai, FakeAI)
    assert options == {"allow_removals": False, "rebuild": None}
    assert connections.calls == [("postgresql://unused", True)]
    conn.close.assert_called_once_with()


class Scans:
    """`run_scan` for the CLI: records the arguments of each call, returns a summary or raises."""

    def __init__(self, failed: int = 0, error: Exception | None = None) -> None:
        self.failed = failed
        self.error = error
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> ScanSummary:
        self.calls.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return ScanSummary(
            indexed=3, unchanged=40, inactivated=1, skipped=2, failed=self.failed, run_id=7
        )


@pytest.mark.parametrize(
    "error",
    [
        DuplicateGuideError("two guides share the file name 'X.pdf': A/X.pdf and B/X.pdf"),
        MassRemovalError("refusing to inactivate 50 of 50 active guides as removed files"),
    ],
)
def test_scan_reports_a_refused_scan(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    monkeypatch.setattr(cli, "run_scan", Scans(error=error))

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == 1
    assert result.stderr == f"{error}\n"
    assert result.stdout == ""


def test_scan_allow_removals_is_passed_on(wired: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    scans = Scans()
    monkeypatch.setattr(cli, "run_scan", scans)

    result = runner.invoke(cli.app, ["scan", "--allow-removals"])

    assert result.exit_code == 0, result.output
    [(_, options)] = scans.calls
    assert options["allow_removals"] is True


def test_the_scheduled_scan_never_allows_removals_or_rebuilds(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    scans = Scans()
    monkeypatch.setattr(cli, "run_scan", scans)
    [job] = cli.build_scheduler(wired).get_jobs()

    job.func(*job.args, **job.kwargs)

    [(_, options)] = scans.calls
    assert options == {"allow_removals": False, "rebuild": None}


@pytest.mark.parametrize(
    ("args", "rebuild"),
    [
        (["--rebuild"], Rebuild(None)),
        (["--rebuild", "--guide", "pay"], Rebuild(frozenset({"PAY"}))),
        (["--rebuild", "--guide", " Abs ", "--guide", "TNA"], Rebuild(frozenset({"ABS", "TNA"}))),
    ],
)
def test_scan_rebuild_selects_guides_by_module_code(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, args: list[str], rebuild: Rebuild
) -> None:
    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    scans = Scans()
    monkeypatch.setattr(cli, "run_scan", scans)

    result = runner.invoke(cli.app, ["scan", *args])

    assert result.exit_code == 0, result.output
    [(_, options)] = scans.calls
    assert options == {"allow_removals": False, "rebuild": rebuild}


def test_scan_guide_without_rebuild_is_refused(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "run_scan", _refuse)

    result = runner.invoke(cli.app, ["scan", "--guide", "PAY"])

    assert result.exit_code == 2
    assert result.stderr == "--guide selects guides to rebuild; use it with --rebuild.\n"


def test_scan_rebuild_of_an_unknown_module_exits_2(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    error = UnknownModuleError("no guide in GUIDES_DIR has the module code XYZ")
    monkeypatch.setattr(cli, "run_scan", Scans(error=error))

    result = runner.invoke(cli.app, ["scan", "--rebuild", "--guide", "xyz"])

    assert result.exit_code == 2
    assert result.stderr == "no guide in GUIDES_DIR has the module code XYZ\n"


def test_scan_checks_the_models_before_parsing(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[object] = []

    class Recording(FakeAI):
        def verify_models(self, *, probe_vision: bool = False) -> None:
            events.append(("verify", probe_vision))

    def scanned(*args: Any, **kwargs: Any) -> ScanSummary:
        events.append("scan")
        return Scans()(*args, **kwargs)

    monkeypatch.setattr(cli, "get_ai_client", lambda s: Recording())
    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    monkeypatch.setattr(cli, "run_scan", scanned)

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == 0, result.output
    assert events == [("verify", True), "scan"]


@pytest.mark.parametrize(
    "error",
    [
        ModelCheckError("VISION_MODEL 'gpt-x' was not found in the OpenAI account"),
        AIRetryableError("OpenAI models (gpt-x) could not connect"),
        MissingSettingError("OPENAI_API_KEY is not set"),
    ],
)
def test_scan_stops_with_exit_2_when_the_model_check_fails(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    class Failing(FakeAI):
        def verify_models(self, *, probe_vision: bool = False) -> None:
            raise error

    def client(settings: Settings) -> FakeAI:
        if isinstance(error, MissingSettingError):
            raise error
        return Failing()

    monkeypatch.setattr(cli, "get_ai_client", client)
    monkeypatch.setattr(cli, "run_scan", _refuse)  # nothing parsed, no database (connect too)

    result = runner.invoke(cli.app, ["scan"])

    assert result.exit_code == 2
    assert result.stderr == f"Model check failed: {error}\n"
    assert result.stdout == ""


def test_serve_verifies_models_before_scheduling_and_does_not_connect(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[object] = []

    class Recording(FakeAI):
        def verify_models(self, *, probe_vision: bool = False) -> None:
            events.append(("verify", probe_vision))

    monkeypatch.setattr(cli, "get_ai_client", lambda s: Recording())
    monkeypatch.setattr(cli, "run_forever", lambda scheduler, service: events.append(service))

    result = runner.invoke(cli.app, ["serve"])

    assert result.exit_code == 0, result.output
    assert events == [("verify", True), "guide_ingestor"]


def test_search_prints_results_and_passes_its_arguments(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = Mock()
    connections = Connections(conn)
    monkeypatch.setattr(cli, "connect", connections)
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def fake_search(*args: Any, **kwargs: Any) -> SearchResult:
        calls.append((args, kwargs))
        return SearchResult([], [])

    monkeypatch.setattr(cli, "search_kb", fake_search)

    result = runner.invoke(
        cli.app, ["search", "leave balance", "--company", "42", "--module", "abs"]
    )

    assert result.exit_code == 0, result.output
    assert result.stdout == "GUIDES\n(none)\n\nTICKETS\n(none)\n"
    [(args, kwargs)] = calls
    assert args == ("leave balance", 42, "abs")
    assert kwargs["conn"] is conn and kwargs["settings"] is wired
    assert isinstance(kwargs["ai"], FakeAI)
    assert connections.calls == [("postgresql://unused", True)]
    conn.close.assert_called_once_with()


def test_search_masks_with_the_real_masker_and_prints_the_results(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = Mock()
    conn.execute.return_value = []  # no guides in the database: the allow-list is the file only
    monkeypatch.setattr(cli, "connect", Connections(conn))
    ai = FakeAI()
    monkeypatch.setattr(cli, "get_ai_client", lambda s: ai)
    hit = Hit(
        chunk_id=uuid4(),
        document_id=uuid4(),
        source_id="HBS-HRM-ABS-UGD.pdf",
        title="Absence",
        heading_path="Absence > Leave Balance",
        chunk_type="section",
        content="Open Leave Balance to see the days left.",
        score=0.0328,
        images=(),
        closed_at=None,
        company_id=None,
    )
    searched: list[str] = []

    def fake_run(conn: Any, qvec: Any, text: str, *args: Any, **kwargs: Any) -> SearchResult:
        searched.append(text)
        return SearchResult([hit], [])

    monkeypatch.setattr(search_module, "_run", fake_run)
    clear_masker_cache()
    try:
        result = runner.invoke(cli.app, ["search", "jane@example.com cannot see leave balance"])
    finally:
        clear_masker_cache()

    assert result.exit_code == 0, result.output
    assert "Absence > Leave Balance  [hybrid]" in result.stdout
    assert "jane@example.com" not in result.stdout
    assert [m.text for m in ai.embed_masked_inputs] == ["<EMAIL_1> cannot see leave balance"]
    assert searched == ["<EMAIL_1> cannot see leave balance"]
    assert ai.embed_text_inputs == []


def test_search_explains_a_missing_spacy_model(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "connect", Connections(Mock()))

    def unavailable(*args: Any, **kwargs: Any) -> SearchResult:
        raise MaskingUnavailableError("The spaCy model en_core_web_lg is not installed")

    monkeypatch.setattr(cli, "search_kb", unavailable)

    result = runner.invoke(cli.app, ["search", "leave balance"])

    assert result.exit_code == 2
    assert result.stderr == (
        "Search needs the spaCy model en_core_web_lg for masking; run `uv sync` to install it.\n"
    )
    assert result.stdout == ""


def test_search_explains_a_bad_client_patterns_file(
    wired: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    message = "MASKING_CLIENT_PATTERNS_FILE is set but the file does not exist; fix the setting."

    def bad_file(*args: Any, **kwargs: Any) -> SearchResult:
        raise ClientPatternsError(message)

    monkeypatch.setattr(cli, "search_kb", bad_file)

    result = runner.invoke(cli.app, ["search", "leave balance"])

    assert result.exit_code == 2
    assert result.stderr == f"Search cannot load the masking client patterns: {message}\n"
    assert result.stdout == ""


def test_search_exits_2_when_the_client_patterns_file_is_not_utf8(
    wired: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kb_core.masking import client_patterns

    monkeypatch.setattr(cli, "connect", Connections(Mock()))
    path = tmp_path / "patterns.json"
    path.write_bytes(b'{"42": ["SECRET\xffPATTERN"]}')

    def load_bad_file(*args: Any, **kwargs: Any) -> SearchResult:
        client_patterns.load(path)
        raise AssertionError("the load must fail")

    monkeypatch.setattr(cli, "search_kb", load_bad_file)

    result = runner.invoke(cli.app, ["search", "leave balance"])

    assert result.exit_code == 2
    assert result.stderr.startswith("Search cannot load the masking client patterns: ")
    assert str(path) in result.stderr and "SECRET" not in result.stderr
    assert result.stdout == ""
