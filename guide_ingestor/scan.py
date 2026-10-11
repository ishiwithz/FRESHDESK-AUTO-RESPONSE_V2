"""The guide scan: every PDF in GUIDES_DIR is indexed, unchanged, skipped, failed or inactivated.

Scans never overlap: each holds a session advisory lock (`SCAN_LOCK_KEY`) for its whole run and a
second scan waits. Each file is read once; a guide is unchanged when its SHA-256 and its chunks'
embedding model match the active version, and then it is neither parsed nor sent to the AI. One
guide failing is recorded with a short reason and the scan goes on (decision 47); a guide whose
file is gone becomes inactive (`file_removed`), never deleted (rule 6). A scan that would
inactivate more than half of the active guides refuses to run unless removals are allowed
(decision 60). A rebuild builds the selected guides again although they are unchanged, as a new
version that reuses the cached image descriptions (decision 61).
"""

import hashlib
import logging
import re
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from guide_ingestor.naming import DuplicateGuideError, GuideFile, discover_guides
from guide_ingestor.pdf_parse import PdfParseError, PdfParser
from guide_ingestor.pipeline import GuideBuildError, build_guide
from kb_core.ai import AIClient, AIError
from kb_core.config import Settings
from kb_core.store import (
    Conn,
    ItemOutcome,
    active_embedding_models,
    active_source_ids,
    finish_run,
    get_active,
    inactivate,
    publish_version,
    record_item,
    start_run,
    upsert_module,
)

log = logging.getLogger(__name__)

SCAN_LOCK_KEY = 72_000_001
UNMATCHED_DETAIL = "name does not match GUIDE_FILE_PATTERN"
REBUILD_DETAIL = "rebuild"  # an `indexed` item that was built again although unchanged
_OUTCOMES = ("indexed", "unchanged", "inactivated", "skipped", "failed")
_STATS = (
    *_OUTCOMES,
    "oversized",
    "unplaced_images",
    "undescribed_images",
    "no_revision_cut",
    "no_contents_start",
)
_REASON_CHARS = 200


class GuidesFolderMissingError(FileNotFoundError):
    """GUIDES_DIR does not exist (or is not a folder)."""


class MassRemovalError(RuntimeError):
    """The scan would inactivate more than half of the active guides (decision 60)."""


class UnknownModuleError(ValueError):
    """A rebuild names a module code that no guide in GUIDES_DIR has (decision 61)."""


# Errors whose message is written for people and holds no guide text; any other error is
# reported by its type only (a database error can quote the row it refused).
_READABLE_ERRORS = (
    PdfParseError,
    AIError,
    GuideBuildError,
    DuplicateGuideError,
    MassRemovalError,
    UnknownModuleError,
    OSError,
)


@dataclass(frozen=True)
class Rebuild:
    """Guides a scan builds again although unchanged (decision 61): every guide in GUIDES_DIR,
    or every guide of the given module codes, country variants included."""

    modules: frozenset[str] | None = None  # upper-case module codes; None: every guide

    def selects(self, guide: GuideFile) -> bool:
        return self.modules is None or guide.module_code in self.modules


@dataclass
class ScanSummary:
    indexed: int
    unchanged: int
    inactivated: int
    skipped: int
    failed: int
    run_id: int


def require_guides_dir(path: Path) -> None:
    if not path.is_dir():
        raise GuidesFolderMissingError(f"Guides folder not found: {path}")


def run_scan(
    conn: Conn,
    settings: Settings,
    ai: AIClient,
    parser: PdfParser,
    *,
    allow_removals: bool = False,
    rebuild: Rebuild | None = None,
) -> ScanSummary:
    """One scan under the scan lock, recorded in `ingestion_runs` and `ingestion_items`.

    The run is `succeeded` when every file was handled (failed guides are counted in its stats);
    it is `failed`, and the error is raised, when the scan itself stops (no guides folder,
    duplicate file names, more than half of the active guides gone without `allow_removals`, a
    rebuild of a module code no guide has, a database error).
    """
    with _scan_lock(conn):
        run_id = start_run(conn, "guide", "scan")
        counts: Counter[str] = Counter()
        try:
            _scan(
                conn,
                run_id,
                settings,
                ai,
                parser,
                counts,
                allow_removals=allow_removals,
                rebuild=rebuild,
            )
        except Exception as exc:
            if not conn.broken:
                finish_run(conn, run_id, "failed", _stats(counts), _reason(exc))
            raise
        finish_run(conn, run_id, "succeeded", _stats(counts))
    log.info("guide scan finished", extra={"run_id": run_id, **_stats(counts)})
    return ScanSummary(**{outcome: counts[outcome] for outcome in _OUTCOMES}, run_id=run_id)


@contextmanager
def _scan_lock(conn: Conn) -> Iterator[None]:
    conn.execute("SELECT pg_advisory_lock(%s)", (SCAN_LOCK_KEY,))
    try:
        yield
    finally:
        if not conn.broken:  # a lost connection has released its session lock already
            conn.execute("SELECT pg_advisory_unlock(%s)", (SCAN_LOCK_KEY,))


def _scan(
    conn: Conn,
    run_id: int,
    settings: Settings,
    ai: AIClient,
    parser: PdfParser,
    counts: Counter[str],
    *,
    allow_removals: bool,
    rebuild: Rebuild | None,
) -> None:
    require_guides_dir(settings.guides_dir)
    pattern = re.compile(settings.guide_file_pattern)
    guides, unmatched = discover_guides(settings.guides_dir, pattern)
    if rebuild is not None:
        _require_known_modules(rebuild, guides)
    if not allow_removals:
        _refuse_mass_removal(conn, guides, settings.guides_dir)
    _upsert_modules(conn, guides)
    for path in unmatched:
        name = path.relative_to(settings.guides_dir).as_posix()
        _record(conn, run_id, name, "skipped", counts, UNMATCHED_DETAIL)
    for guide in guides:
        forced = rebuild is not None and rebuild.selects(guide)
        _scan_guide(conn, run_id, guide, settings, ai, parser, counts, forced=forced)
    for source_id in sorted(active_source_ids(conn, "guide") - {g.source_id for g in guides}):
        if inactivate(conn, "guide", source_id, "file_removed"):
            _record(conn, run_id, source_id, "inactivated", counts)


def _refuse_mass_removal(conn: Conn, guides: Sequence[GuideFile], guides_dir: Path) -> None:
    """Raise before anything is written when more than half of the active guides would become
    `file_removed`, an empty folder included (a second checkout, a wrong GUIDES_DIR)."""
    active = active_source_ids(conn, "guide")
    removed = active - {guide.source_id for guide in guides}
    if len(removed) * 2 > len(active):
        raise MassRemovalError(
            f"refusing to inactivate {len(removed)} of {len(active)} active guides as removed "
            "files (more than half): check GUIDES_DIR or run `scan --allow-removals` "
            f"({guides_dir})"
        )


def _require_known_modules(rebuild: Rebuild, guides: Sequence[GuideFile]) -> None:
    unknown = sorted((rebuild.modules or frozenset()) - {guide.module_code for guide in guides})
    if unknown:
        raise UnknownModuleError(f"no guide in GUIDES_DIR has the module code {', '.join(unknown)}")


def _upsert_modules(conn: Conn, guides: Sequence[GuideFile]) -> None:
    """One name per module code (R10): the shortest folder name of its base guides (ties:
    alphabetical) replaces the stored name; a code with only country variants or root-level PDFs
    is inserted with a variant's module name (or the code) and never renamed."""
    by_code: defaultdict[str, list[GuideFile]] = defaultdict(list)
    for guide in guides:
        by_code[guide.module_code].append(guide)
    for code, members in sorted(by_code.items()):
        bases = [g.folder for g in members if g.folder and g.country is None]
        if bases:
            upsert_module(conn, code, _shortest(bases), overwrite_name=True)
            continue
        variants = [g.module_name for g in members if g.folder]
        upsert_module(conn, code, _shortest(variants) if variants else code, overwrite_name=False)


def _shortest(names: Sequence[str]) -> str:
    return min(names, key=lambda name: (len(name), name))


def _scan_guide(
    conn: Conn,
    run_id: int,
    guide: GuideFile,
    settings: Settings,
    ai: AIClient,
    parser: PdfParser,
    counts: Counter[str],
    *,
    forced: bool = False,
) -> None:
    """Index the guide unless it is unchanged; `forced` (a rebuild) indexes it anyway."""
    try:
        data = guide.path.read_bytes()
        if not forced and _unchanged(conn, guide.source_id, hashlib.sha256(data).hexdigest(), ai):
            _record(conn, run_id, guide.source_id, "unchanged", counts)
            return
        version = build_guide(conn, ai, parser, guide, data, settings)
        publish_version(
            conn,
            version.document,
            version.chunks,
            ai.embedding_model_id,
            chunk_images=version.chunk_images,
            links=version.links,
        )
    except Exception as exc:
        _record(conn, run_id, guide.source_id, "failed", counts, _reason(exc))
        log.debug("guide failure", exc_info=True, extra={"run_id": run_id, "file": guide.source_id})
        return
    counts["oversized"] += version.oversized
    counts["unplaced_images"] += version.unplaced_images
    counts["undescribed_images"] += version.undescribed_images
    counts["no_revision_cut"] += version.no_revision_cut
    counts["no_contents_start"] += version.no_contents_start
    detail = REBUILD_DETAIL if forced else None
    _record(conn, run_id, guide.source_id, "indexed", counts, detail, chunks=len(version.chunks))


def _unchanged(conn: Conn, source_id: str, digest: str, ai: AIClient) -> bool:
    active = get_active(conn, "guide", source_id)
    return (
        active is not None
        and active.content_hash == digest
        and active_embedding_models(conn, "guide", source_id) == {ai.embedding_model_id}
    )


def _record(
    conn: Conn,
    run_id: int,
    source_id: str,
    outcome: ItemOutcome,
    counts: Counter[str],
    detail: str | None = None,
    **fields: int,
) -> None:
    record_item(conn, run_id, "guide", source_id, outcome, detail)
    counts[outcome] += 1
    level = logging.WARNING if outcome in ("failed", "skipped") else logging.INFO
    extra = {"run_id": run_id, "file": source_id, "outcome": outcome, "detail": detail, **fields}
    log.log(level, f"guide {outcome}", extra=extra)


def _reason(exc: Exception) -> str:
    """A short reason for `ingestion_items` / `ingestion_runs`, never guide text."""
    if isinstance(exc, _READABLE_ERRORS):
        return f"{type(exc).__name__}: {exc}"[:_REASON_CHARS]
    return type(exc).__name__


def _stats(counts: Counter[str]) -> dict[str, int]:
    return {key: counts[key] for key in _STATS}
