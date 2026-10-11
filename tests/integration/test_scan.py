"""`run_scan` over a temporary guides tree (FakeAI, FakeParser, the test database)."""

import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psycopg
import pytest
from typer.testing import CliRunner

import guide_ingestor.cli as cli
from guide_ingestor.naming import DuplicateGuideError
from guide_ingestor.scan import (
    SCAN_LOCK_KEY,
    GuidesFolderMissingError,
    MassRemovalError,
    Rebuild,
    ScanSummary,
    UnknownModuleError,
    run_scan,
)
from kb_core.ai import AIFatalError, AIRetryableError
from kb_core.config import Settings
from kb_core.db import connect
from tests.support.fake_ai import FakeAI
from tests.support.fake_guides import (
    BROKEN,
    STAFF_NAME,
    FakeParser,
    NoRevisionParser,
    StaleContentsParser,
    standard_body,
    write_guide,
)

type Conn = psycopg.Connection[dict[str, Any]]

ABS = "HBS-HRM-ABS-UGD.pdf"
PAY = "HBS-HRM-PAY-UGD.pdf"


class NewModelAI(FakeAI):
    embedding_model_id = "fake-embedding-v2@1024"


class FailingAI(FakeAI):
    """Fails like a rate limit whenever a batch holds text of the Payroll guide."""

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if any("> Payroll >" in text for text in texts):
            raise AIRetryableError("OpenAI embeddings (fake) failed with status 429")
        return super().embed_texts(texts)


class HugeDescriptionAI(FakeAI):
    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        super().describe_image(png, context, max_output_tokens=max_output_tokens)
        return " ".join(["grid"] * 900)


class RefusingAI(FakeAI):
    """The vision API refuses every image with `status`."""

    def __init__(self, status: int) -> None:
        super().__init__()
        self.status = status

    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        raise AIFatalError(f"OpenAI responses (fake) failed with status {self.status}", self.status)


class Borrowed:
    """The test's connection for code that closes what it opened."""

    def __init__(self, conn: Conn) -> None:
        self._conn = conn

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def close(self) -> None:
        pass


@pytest.fixture
def kb(db: Conn) -> Conn:
    """The test database with no active guide (rows other tests committed are set aside)."""
    db.execute(
        "UPDATE kb_documents SET status = 'inactive' "
        "WHERE source_type = 'guide' AND status = 'active'"
    )
    return db


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    guides = tmp_path / "guides"
    write_guide(guides / "Absence Management" / ABS, standard_body("leave"))
    write_guide(guides / "Payroll" / PAY, standard_body("salary"))
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://unused",
        guides_dir=guides,
        images_dir=tmp_path / "images",
    )


def _scan(
    conn: Conn,
    settings: Settings,
    ai: FakeAI | None = None,
    parser: FakeParser | None = None,
    **options: Any,
) -> ScanSummary:
    return run_scan(conn, settings, ai or FakeAI(), parser or FakeParser(), **options)


def _counts(summary: ScanSummary) -> tuple[int, int, int, int, int]:
    return (
        summary.indexed,
        summary.unchanged,
        summary.inactivated,
        summary.skipped,
        summary.failed,
    )


def _documents(conn: Conn, source_id: str) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM kb_documents WHERE source_type = 'guide' AND source_id = %s "
        "ORDER BY version",
        (source_id,),
    ).fetchall()


def _chunks(conn: Conn, document_id: Any) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM kb_chunks WHERE document_id = %s ORDER BY chunk_index", (document_id,)
    ).fetchall()


def _items(conn: Conn, run_id: int) -> dict[str, tuple[str, str | None]]:
    rows = conn.execute(
        "SELECT source_id, outcome, detail FROM ingestion_items WHERE run_id = %s", (run_id,)
    ).fetchall()
    return {r["source_id"]: (r["outcome"], r["detail"]) for r in rows}


def _run(conn: Conn, run_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM ingestion_runs WHERE id = %s", (run_id,)).fetchone()
    assert row is not None
    return row


def _module_names(conn: Conn, *codes: str) -> dict[str, str]:
    rows = conn.execute(
        "SELECT code, name FROM modules WHERE code = ANY(%s)", (list(codes),)
    ).fetchall()
    return {r["code"]: r["name"] for r in rows}


# --- first scan, unchanged, changed, removed ---------------------------------------------------


def test_first_scan_indexes_guides(kb: Conn, settings: Settings) -> None:
    summary = _scan(kb, settings)

    assert _counts(summary) == (2, 0, 0, 0, 0)
    for source_id, code, module in ((ABS, "ABS", "Absence Management"), (PAY, "PAY", "Payroll")):
        [doc] = _documents(kb, source_id)
        assert (doc["version"], doc["status"], doc["module_code"]) == (1, "active", code)
        chunks = _chunks(kb, doc["id"])
        assert len(chunks) == 2
        for chunk in chunks:
            assert chunk["module_code"] == code
            assert chunk["heading_path"].startswith(f"PeoplesHR > {module} > 1 Overview")
            assert chunk["embedding_model"] == "fake-embedding@1024"
            assert chunk["is_active"] is True
            assert STAFF_NAME not in chunk["content"]
        images = kb.execute(
            "SELECT count(*) AS n FROM kb_chunk_images WHERE chunk_id = %s", (chunks[1]["id"],)
        ).fetchone()
        assert images is not None and images["n"] == 1
        links = kb.execute(
            "SELECT target_code FROM kb_document_links WHERE from_document = %s", (doc["id"],)
        ).fetchall()
        assert [r["target_code"] for r in links] == ["HBS-HRM-SOL"]
    assert _module_names(kb, "ABS", "PAY") == {"ABS": "Absence Management", "PAY": "Payroll"}
    run = _run(kb, summary.run_id)
    assert (run["service"], run["mode"], run["status"], run["error"]) == (
        "guide",
        "scan",
        "succeeded",
        None,
    )
    assert run["stats"] == {
        "indexed": 2,
        "unchanged": 0,
        "inactivated": 0,
        "skipped": 0,
        "failed": 0,
        "oversized": 0,
        "unplaced_images": 0,
        "undescribed_images": 0,
        "no_revision_cut": 0,
        "no_contents_start": 0,
    }
    assert run["finished_at"] is not None
    assert _items(kb, summary.run_id) == {ABS: ("indexed", None), PAY: ("indexed", None)}


def test_rescan_unchanged_makes_no_ai_calls(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)
    ai, parser = FakeAI(), FakeParser()

    summary = _scan(kb, settings, ai, parser)

    assert _counts(summary) == (0, 2, 0, 0, 0)
    assert ai.call_count == 0
    assert parser.parsed == []  # not even parsed
    assert _items(kb, summary.run_id) == {ABS: ("unchanged", None), PAY: ("unchanged", None)}
    assert [d["version"] for d in _documents(kb, ABS)] == [1]


def test_changed_file_creates_version_2(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)
    write_guide(settings.guides_dir / "Absence Management" / ABS, standard_body("holiday"))

    summary = _scan(kb, settings)

    assert _counts(summary) == (1, 1, 0, 0, 0)
    old, new = _documents(kb, ABS)
    assert (old["version"], old["status"], old["status_reason"]) == (1, "inactive", "superseded")
    assert (new["version"], new["status"]) == (2, "active")
    assert all(not c["is_active"] for c in _chunks(kb, old["id"]))
    new_chunks = _chunks(kb, new["id"])
    assert new_chunks and all(c["is_active"] for c in new_chunks)
    assert "holiday" in new_chunks[0]["content"]


def test_removed_file_inactivates(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)
    (settings.guides_dir / "Payroll" / PAY).unlink()

    summary = _scan(kb, settings)

    assert _counts(summary) == (0, 1, 1, 0, 0)
    [doc] = _documents(kb, PAY)  # the row is kept (rule 6) ...
    assert (doc["status"], doc["status_reason"]) == ("inactive", "file_removed")
    chunks = _chunks(kb, doc["id"])
    assert len(chunks) == 2 and not any(c["is_active"] for c in chunks)  # ... and its chunks
    assert _items(kb, summary.run_id)[PAY] == ("inactivated", None)


def test_model_change_reindexes(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)

    summary = _scan(kb, settings, NewModelAI())

    assert _counts(summary) == (2, 0, 0, 0, 0)
    for source_id in (ABS, PAY):
        old, new = _documents(kb, source_id)
        assert (old["status"], new["status"], new["version"]) == ("inactive", "active", 2)
        assert {c["embedding_model"] for c in _chunks(kb, new["id"])} == {"fake-embedding-v2@1024"}


# --- rebuild (decision 61) ---------------------------------------------------------------------


def test_rebuild_makes_a_new_version_of_unchanged_guides(kb: Conn, settings: Settings) -> None:
    parser = FakeParser()  # the same image bytes as the first scan: descriptions are cached
    _scan(kb, settings, parser=parser)
    ai = FakeAI()

    summary = _scan(kb, settings, ai, parser, rebuild=Rebuild())

    assert _counts(summary) == (2, 0, 0, 0, 0)
    assert ai.describe_inputs == []  # cached descriptions reused
    assert len(ai.embed_text_inputs) == 4
    for source_id in (ABS, PAY):
        old, new = _documents(kb, source_id)
        assert (old["version"], old["status"], old["status_reason"]) == (
            1,
            "inactive",
            "superseded",
        )
        assert (new["version"], new["status"]) == (2, "active")
        assert new["content_hash"] == old["content_hash"]  # same file, no unique key hit
        assert all(not c["is_active"] for c in _chunks(kb, old["id"]))  # kept, never deleted
        assert all(c["is_active"] for c in _chunks(kb, new["id"]))
    assert _items(kb, summary.run_id) == {ABS: ("indexed", "rebuild"), PAY: ("indexed", "rebuild")}

    again = _scan(kb, settings, parser=parser)
    assert _counts(again) == (0, 2, 0, 0, 0)  # a plain scan after it: unchanged


def test_rebuild_of_one_module_takes_its_country_variants(kb: Conn, settings: Settings) -> None:
    variant = "HBS-HRM-PAY-PHIL-UGD.pdf"
    write_guide(settings.guides_dir / "Payroll - Philippines" / variant, standard_body("pay"))
    _scan(kb, settings)

    summary = _scan(kb, settings, rebuild=Rebuild(frozenset({"PAY"})))

    assert _counts(summary) == (2, 1, 0, 0, 0)
    items = _items(kb, summary.run_id)
    assert items == {
        ABS: ("unchanged", None),
        PAY: ("indexed", "rebuild"),
        variant: ("indexed", "rebuild"),
    }
    assert [d["version"] for d in _documents(kb, variant)] == [1, 2]
    assert [d["version"] for d in _documents(kb, ABS)] == [1]


def test_rebuild_of_an_unknown_module_fails_the_run(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)
    parser = FakeParser()

    with pytest.raises(UnknownModuleError, match="module code XYZ"):
        _scan(kb, settings, parser=parser, rebuild=Rebuild(frozenset({"XYZ", "PAY"})))

    run = kb.execute("SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run is not None
    assert (run["status"], run["error"]) == (
        "failed",
        "UnknownModuleError: no guide in GUIDES_DIR has the module code XYZ",
    )
    assert parser.parsed == []
    assert [d["version"] for d in _documents(kb, PAY)] == [1]


# --- failures ----------------------------------------------------------------------------------


def test_scan_isolates_failing_guide(
    kb: Conn, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = settings.guides_dir / "Broken" / "HBS-HRM-BRK-UGD.pdf"
    broken.parent.mkdir()
    broken.write_bytes(BROKEN + b" not a pdf")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda level: None)
    monkeypatch.setattr(cli, "get_ai_client", lambda s: FakeAI())
    monkeypatch.setattr(cli, "PyMuPdf4LlmParser", FakeParser)
    monkeypatch.setattr(cli, "connect", lambda *args, **kwargs: Borrowed(kb))

    result = CliRunner().invoke(cli.app, ["scan"])

    assert result.exit_code == 1, result.output
    line = result.stdout.strip().splitlines()[-1]
    assert line.startswith("indexed=2 unchanged=0 inactivated=0 skipped=0 failed=1 run_id=")
    run_id = int(line.rsplit("=", 1)[1])
    items = _items(kb, run_id)
    assert items[ABS] == ("indexed", None) and items[PAY] == ("indexed", None)
    assert items["HBS-HRM-BRK-UGD.pdf"] == (
        "failed",
        "PdfParseError: HBS-HRM-BRK-UGD.pdf: not a readable PDF",
    )
    assert _documents(kb, "HBS-HRM-BRK-UGD.pdf") == []
    assert _run(kb, run_id)["stats"]["failed"] == 1


def test_ai_failure_publishes_nothing(kb: Conn, settings: Settings) -> None:
    summary = _scan(kb, settings, FailingAI())

    assert _counts(summary) == (1, 0, 0, 0, 1)
    assert _documents(kb, PAY) == []  # no half version
    outcome, detail = _items(kb, summary.run_id)[PAY]
    assert outcome == "failed"
    assert detail == "AIRetryableError: OpenAI embeddings (fake) failed with status 429"

    retry = _scan(kb, settings)

    assert _counts(retry) == (1, 1, 0, 0, 0)
    [doc] = _documents(kb, PAY)
    assert (doc["version"], doc["status"]) == (1, "active")


def test_duplicate_file_names_fail_the_run_and_inactivate_nothing(
    kb: Conn, settings: Settings
) -> None:
    _scan(kb, settings)
    write_guide(settings.guides_dir / "Copy" / ABS, standard_body("leave"))

    with pytest.raises(DuplicateGuideError):
        _scan(kb, settings)

    run = kb.execute("SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run is not None
    assert run["status"] == "failed"
    assert run["error"].startswith("DuplicateGuideError: two guides share the file name")
    assert [d["status"] for d in _documents(kb, ABS)] == ["active"]
    assert [d["status"] for d in _documents(kb, PAY)] == ["active"]


def _active(conn: Conn) -> set[str]:
    rows = conn.execute(
        "SELECT source_id FROM kb_documents WHERE source_type = 'guide' AND status = 'active'"
    ).fetchall()
    return {r["source_id"] for r in rows}


def _empty_the_folder(settings: Settings) -> None:
    for pdf in settings.guides_dir.rglob("*.pdf"):
        pdf.unlink()


def test_an_empty_guides_folder_inactivates_nothing(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)
    _empty_the_folder(settings)
    write_guide(settings.guides_dir / "Loan" / "HBS-HRM-LNM-UGD.pdf", standard_body("loan"))
    ai, parser = FakeAI(), FakeParser()

    with pytest.raises(MassRemovalError, match="refusing to inactivate 2 of 2 active guides"):
        _scan(kb, settings, ai, parser)

    run = kb.execute("SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run is not None
    assert run["status"] == "failed"
    assert run["error"].startswith("MassRemovalError: refusing to inactivate 2 of 2 active guides")
    assert "--allow-removals" in run["error"]
    assert _active(kb) == {ABS, PAY}  # nothing inactivated ...
    assert parser.parsed == [] and ai.call_count == 0  # ... and nothing indexed
    assert _items(kb, run["id"]) == {}


def test_removing_half_of_the_guides_is_allowed(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)
    (settings.guides_dir / "Payroll" / PAY).unlink()

    summary = _scan(kb, settings)

    assert _counts(summary) == (0, 1, 1, 0, 0)  # 1 of 2 is not more than half
    assert _active(kb) == {ABS}


def test_allow_removals_lets_the_scan_inactivate_every_guide(kb: Conn, settings: Settings) -> None:
    _scan(kb, settings)
    _empty_the_folder(settings)

    summary = _scan(kb, settings, allow_removals=True)

    assert _counts(summary) == (0, 0, 2, 0, 0)
    assert _active(kb) == set()
    assert [d["status_reason"] for d in _documents(kb, ABS)] == ["file_removed"]


def test_missing_guides_folder_fails_the_run(kb: Conn, settings: Settings) -> None:
    missing = settings.model_copy(update={"guides_dir": settings.guides_dir / "nope"})

    with pytest.raises(GuidesFolderMissingError, match="Guides folder not found: "):
        _scan(kb, missing)

    run = kb.execute("SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run is not None
    assert run["status"] == "failed"
    assert (
        run["error"] == f"GuidesFolderMissingError: Guides folder not found: {missing.guides_dir}"
    )


# --- names, stats, lock ------------------------------------------------------------------------


def test_unmatched_name_skipped(kb: Conn, settings: Settings) -> None:
    write_guide(settings.guides_dir / "Absence Management" / "Brochure.pdf", "## **1 Overview**")
    parser = FakeParser()

    summary = _scan(kb, settings, parser=parser)

    assert _counts(summary) == (2, 0, 0, 1, 0)
    assert "Brochure.pdf" not in parser.parsed
    assert _items(kb, summary.run_id)["Absence Management/Brochure.pdf"] == (
        "skipped",
        "name does not match GUIDE_FILE_PATTERN",
    )


def test_module_names_are_deterministic(kb: Conn, tmp_path: Path) -> None:
    guides = tmp_path / "tree"
    write_guide(guides / "Appraisal" / "HRM-HBS-PRF-UGD.pdf", standard_body("goal"))
    write_guide(guides / "Performance" / "HRM-HBS-PRF(Reviews)-UGD.pdf", standard_body("review"))
    write_guide(guides / "Payroll - Philippines" / "HBS-HRM-PAY-PHIL-UGD.pdf", standard_body("pay"))
    write_guide(guides / "HBS-HRM-TNA-UGD.pdf", standard_body("shift"))
    kb.execute(
        "INSERT INTO modules (code, name) VALUES ('PAY', 'Payroll (base)') "
        "ON CONFLICT (code) DO UPDATE SET name = EXCLUDED.name"
    )
    kb.execute("UPDATE modules SET name = 'Old name' WHERE code = 'PRF'")
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://unused",
        guides_dir=guides,
        images_dir=tmp_path / "images",
    )
    expected = {"PRF": "Appraisal", "PAY": "Payroll (base)", "TNA": "TNA"}

    _scan(kb, settings)
    assert _module_names(kb, "PRF", "PAY", "TNA") == expected  # shortest base folder wins
    _scan(kb, settings)
    assert _module_names(kb, "PRF", "PAY", "TNA") == expected


def test_run_stats_count_oversized_chunks_and_unplaced_images(kb: Conn, settings: Settings) -> None:
    summary = _scan(kb, settings, HugeDescriptionAI(), FakeParser(unplaced_images=3))

    stats = _run(kb, summary.run_id)["stats"]
    assert (stats["indexed"], stats["oversized"], stats["unplaced_images"]) == (2, 2, 6)


def test_refused_images_are_counted_and_the_guides_indexed(kb: Conn, settings: Settings) -> None:
    summary = _scan(kb, settings, RefusingAI(400))

    assert _counts(summary) == (2, 0, 0, 0, 0)
    assert _run(kb, summary.run_id)["stats"]["undescribed_images"] == 2


def test_an_authentication_error_still_fails_the_guides(kb: Conn, settings: Settings) -> None:
    summary = _scan(kb, settings, RefusingAI(401))

    assert _counts(summary) == (0, 0, 0, 0, 2)
    assert _items(kb, summary.run_id)[ABS] == (
        "failed",
        "AIFatalError: OpenAI responses (fake) failed with status 401",
    )


@pytest.mark.parametrize(
    ("parser", "stat"),
    [(NoRevisionParser(), "no_revision_cut"), (StaleContentsParser(), "no_contents_start")],
)
def test_run_stats_count_guides_with_a_suspect_body(
    kb: Conn, settings: Settings, parser: FakeParser, stat: str
) -> None:
    summary = _scan(kb, settings, parser=parser)

    assert _counts(summary) == (2, 0, 0, 0, 0)  # counted, not failed
    stats = _run(kb, summary.run_id)["stats"]
    assert stats[stat] == 2
    assert stats["no_revision_cut"] + stats["no_contents_start"] == 2


def test_scans_do_not_overlap(kb: Conn, settings: Settings, migrated_dsn: str) -> None:
    holder = connect(migrated_dsn, autocommit=True)
    results: list[ScanSummary] = []
    errors: list[BaseException] = []

    def work() -> None:
        try:
            results.append(_scan(kb, settings))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=work)
    try:
        holder.execute("SELECT pg_advisory_lock(%s)", (SCAN_LOCK_KEY,))
        thread.start()
        assert _wait_for_lock_waiter(holder), "the scan should wait for the scan lock"
        assert thread.is_alive() and results == []
        holder.execute("SELECT pg_advisory_unlock(%s)", (SCAN_LOCK_KEY,))
        thread.join(timeout=30)
    finally:
        holder.close()
        thread.join(timeout=30)
    assert errors == []
    assert [_counts(r) for r in results] == [(2, 0, 0, 0, 0)]
    released = kb.execute(
        "SELECT count(*) AS n FROM pg_locks WHERE locktype = 'advisory' AND objid::bigint = %s",
        (SCAN_LOCK_KEY,),
    ).fetchone()
    assert released is not None and released["n"] == 0  # the scan let go of the lock


def _wait_for_lock_waiter(conn: Conn) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        row = conn.execute(
            "SELECT count(*) AS n FROM pg_locks "
            "WHERE locktype = 'advisory' AND objid::bigint = %s AND NOT granted",
            (SCAN_LOCK_KEY,),
        ).fetchone()
        if row is not None and row["n"] > 0:
            return True
        time.sleep(0.05)
    return False
