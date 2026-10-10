"""Real-guide acceptance (spec §4.6): the guide PDFs in `data/user-guides` through the pipeline.

FakeAI and the real parser; the test database holds the image description cache and is rolled
back at the end. Each guide is built at most once per session and shared by the tests here. What
the tests read from the PDFs (Author names, screen names, messages, cross references) stays in
memory, never in test ids or files; Author names are only counted, so no failure prints them.
Guides are git-ignored, so the tests skip when they are missing.

The tests over every guide are also marked `slow` (about seven minutes): they run only when a `-m`
expression asks for them, e.g. `pytest -m realguides tests/integration` (see conftest.py).
"""

import re
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pymupdf
import pytest

import guide_ingestor.sections as sections_module
from guide_ingestor.images import ImageKind, classify, image_hash
from guide_ingestor.naming import GuideFile, discover_guides
from guide_ingestor.outline import body_pages, doc_code_from_pages, find_body, parse_printed_toc
from guide_ingestor.pdf_parse import ParsedDocument, PyMuPdf4LlmParser
from guide_ingestor.pipeline import GuideVersion, build_guide
from guide_ingestor.sections import build_sections, count_tokens, inline_note_tables
from guide_ingestor.tables import normalise_table_blocks
from kb_core.config import Settings
from kb_core.db import connect
from kb_core.store import NewChunk
from kb_core.text import normalise_typography
from tests.support.fake_ai import FakeAI

type Conn = psycopg.Connection[dict[str, Any]]

pytestmark = [pytest.mark.realguides]

GUIDES = Path(__file__).resolve().parents[2] / "data/user-guides"
PATTERN = re.compile(Settings.model_fields["guide_file_pattern"].default)
ABSENCE = "HBS-HRM-ABS-UGD.pdf"
LIMIT = 800
APPENDIX_PAGES = range(143, 147)  # spec §4.6: Appendix A, 8.1 Error and Information Messages
CHAPTER_7 = "Leave Entitlement Parameters"

# Spec §4.6: the Absence guide V 2.5.1 measured with FakeAI (short image texts); ±10% allowed.
ABSENCE_FACTS = {
    "printed contents entries": 81,
    "numbered sections": 117,
    "sections confirmed by the contents": 81,
    "sections deeper than the contents": 36,
    "heading-only sections": 25,
    "sections over 800 tokens": 15,
    "body tokens": 46_516,
    "chunks": 145,
    "section chunks": 112,
    "table_rows chunks": 23,
    "error_messages chunks": 10,
    "error message lines": 77,
    "embed_text tokens": 52_335,
    "raster instances": 142,
    "distinct images": 132,
    "images at least 300x150": 23,
    "screenshots": 22,
    "icons": 104,
    "decorative images": 6,
    "images shown in chunks": 126,
    "chunk image links": 136,
    "document links": 1,
}

_MARKER = re.compile(r"\[\[IMG:\d+:\d+\]\]")
_CHANGE_CONTROL = re.compile(r"^\s*change\s+control\s*$", re.IGNORECASE)
_NAME_SEPARATORS = re.compile(r"\s*(?:&|,|/|\band\b)\s*")
_CODE_START = re.compile(r"^(?:HBS|HRM)[-\u2013_ ](?:HRM|HBS)[-\u2013_]")
_CODE_LINE_TAIL = re.compile(
    r"\s{2,}.*$|\s*(?:External\s*\|\s*Confidential|Page\s+\d+\s+of\s+\d+).*$", re.IGNORECASE
)
_LINK = re.compile(r"(?i:refer\s+to\s+(?:the\s+)?document)\s+((?:HBS-HRM|HRM-HBS)-[A-Z]+)")
_SEPARATOR_ROW = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")


def _guide_files() -> dict[str, GuideFile]:
    if not GUIDES.is_dir():
        return {}
    guides, _ = discover_guides(GUIDES, PATTERN)
    return {guide.source_id: guide for guide in guides}


GUIDE_FILES = _guide_files()


def _normal(text: str) -> str:
    """Comparison form: typography straightened, lower case, one space."""
    return " ".join(normalise_typography(text).casefold().split())


@contextmanager
def _opened(path: Path) -> Iterator[Any]:
    """The PDF in PyMuPDF with the layout analyser off (page loads are far faster without it)."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pymupdf, "_get_layout", None)
        doc = pymupdf.open(path)
        try:
            yield doc
        finally:
            doc.close()


# --- each guide built once --------------------------------------------------------------------


class _KeepingParser(PyMuPdf4LlmParser):
    """The real parser; remembers the document it parsed."""

    def __init__(self) -> None:
        self.parsed: ParsedDocument | None = None

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        self.parsed = super().parse(data, name)
        return self.parsed


@dataclass(frozen=True)
class Built:
    guide: GuideFile
    version: GuideVersion
    parsed: ParsedDocument | None  # kept for the Absence guide only


class Builds:
    """`build_guide` with FakeAI and the real parser, at most once per guide."""

    def __init__(self, conn: Conn, images_dir: Path) -> None:
        self._conn = conn
        self._ai = FakeAI()
        self._settings = Settings(  # type: ignore[call-arg]
            _env_file=None,
            database_url="postgresql://unused",
            guides_dir=GUIDES,
            images_dir=images_dir,
        )
        self._done: dict[str, Built | Exception] = {}

    def __call__(self, name: str) -> Built:
        if name not in self._done:
            self._done[name] = self._build(GUIDE_FILES[name])
        built = self._done[name]
        if isinstance(built, Exception):
            raise built
        return built

    def _build(self, guide: GuideFile) -> Built | Exception:
        parser = _KeepingParser()
        data = guide.path.read_bytes()
        try:
            version = build_guide(self._conn, self._ai, parser, guide, data, self._settings)
        except Exception as exc:  # raised again by every test of this guide
            return exc
        return Built(guide, version, parser.parsed if guide.source_id == ABSENCE else None)


@pytest.fixture(scope="module")
def builds(request: pytest.FixtureRequest) -> Iterator[Builds]:
    if not GUIDE_FILES:
        pytest.skip("real guides not present in data/user-guides")
    conn = connect(request.getfixturevalue("migrated_dsn"))
    try:
        with (
            conn.transaction(force_rollback=True),
            tempfile.TemporaryDirectory(prefix="guide-images-") as images,
        ):
            yield Builds(conn, Path(images))
    finally:
        conn.close()


@pytest.fixture(scope="module")
def absence(builds: Builds) -> Built:
    if ABSENCE not in GUIDE_FILES:
        pytest.skip(f"real guide {ABSENCE} not present")
    return builds(ABSENCE)


def _of_type(chunks: list[NewChunk], chunk_type: str) -> list[NewChunk]:
    return [chunk for chunk in chunks if chunk.chunk_type == chunk_type]


# --- the Absence guide (spec §4.6) ------------------------------------------------------------


def _section_facts(built: Built) -> dict[str, int]:
    parsed = built.parsed
    assert parsed is not None
    toc = parse_printed_toc(parsed)
    pages = body_pages(parsed, find_body(parsed, toc), doc_code_from_pages(parsed))
    kept = build_sections(pages, toc, built.guide.module_name)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sections_module, "HEADING_ONLY_TOKENS", 0)  # heading-only sections stay
        every = build_sections(pages, toc, built.guide.module_name)
    in_toc = {entry.number for entry in toc}
    plain = [
        (s.heading_path, _MARKER.sub("", inline_note_tables(normalise_table_blocks(s.body))))
        for s in kept
    ]
    return {
        "printed contents entries": len(toc),
        "numbered sections": len(every),
        "sections confirmed by the contents": sum(s.number in in_toc for s in every),
        "sections deeper than the contents": sum(s.number not in in_toc for s in every),
        "heading-only sections": len(every) - len(kept),
        "sections over 800 tokens": sum(
            count_tokens(f"{path}\n{body.strip()}") > LIMIT for path, body in plain
        ),
        "body tokens": sum(count_tokens(body.strip()) for _, body in plain),
    }


def _image_facts(parsed: ParsedDocument) -> dict[str, int]:
    """Images by hash, each kind as the pipeline resolves it (a real kind wins over decorative)."""
    entries = [(page.number, image) for page in parsed.pages for image in page.images]
    pages_per_hash: defaultdict[str, set[int]] = defaultdict(set)
    for number, image in entries:
        pages_per_hash[image_hash(image.png)].add(number)
    kinds: dict[str, ImageKind] = {}
    large: set[str] = set()
    for number, image in entries:
        digest = image_hash(image.png)
        kind = classify(image, number, len(pages_per_hash[digest]))
        if kinds.get(digest, "decorative") == "decorative":
            kinds[digest] = kind
        if image.width >= 300 and image.height >= 150:
            large.add(digest)
    counts = Counter(kinds.values())
    return {
        "raster instances": len(entries),
        "distinct images": len(kinds),
        "images at least 300x150": len(large),
        "screenshots": counts["screenshot"],
        "icons": counts["icon"],
        "decorative images": counts["decorative"],
    }


def _chunk_facts(version: GuideVersion) -> dict[str, int]:
    chunks = version.chunks
    errors = _of_type(chunks, "error_messages")
    links = [link for links in version.chunk_images.values() for link in links]
    return {
        "chunks": len(chunks),
        "section chunks": len(_of_type(chunks, "section")),
        "table_rows chunks": len(_of_type(chunks, "table_rows")),
        "error_messages chunks": len(errors),
        "error message lines": sum(len(c.content.split("\n")) - 1 for c in errors),
        "embed_text tokens": sum(count_tokens(c.embed_text) for c in chunks),
        "images shown in chunks": len({digest for digest, _ in links}),
        "chunk image links": len(links),
        "document links": len(version.links),
    }


def test_absence_guide_counts_within_10_percent(absence: Built) -> None:
    assert absence.parsed is not None
    assert absence.version.unplaced_images == 0
    facts = {
        **_section_facts(absence),
        **_image_facts(absence.parsed),
        **_chunk_facts(absence.version),
    }
    assert facts == pytest.approx(ABSENCE_FACTS, rel=0.10)


def test_no_chunk_over_800_tokens(absence: Built) -> None:
    assert absence.version.oversized == 0
    assert max(count_tokens(c.embed_text) for c in absence.version.chunks) <= LIMIT


@dataclass(frozen=True)
class _Line:
    page: int
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


def _appendix_lines(path: Path) -> list[_Line]:
    with _opened(path) as doc:
        return [
            _Line(number, *line["bbox"], text)
            for number in APPENDIX_PAGES
            for block in doc[number - 1].get_text("dict")["blocks"]
            for line in block.get("lines", [])
            if (text := " ".join("".join(span["text"] for span in line["spans"]).split()))
        ]


def _appendix_columns(lines: list[_Line]) -> tuple[list[str], list[_Line]]:
    """Page-column cells (wrapped lines joined) and message-column lines of the appendix table,
    told apart by the x position of the `Page` and `Message` header cells."""
    page_head = next(line for line in lines if line.text == "Page")
    message_head = next(line for line in lines if line.text == "Message")
    table = [line for line in lines if (line.page, line.y0) > (page_head.page, page_head.y0)]
    left = [line for line in table if page_head.x0 - 1 <= line.x0 and line.x1 < message_head.x0]
    right = [line for line in table if line.x0 >= message_head.x0 - 1]
    cells: list[list[_Line]] = []
    for line in left:
        above = cells[-1][-1] if cells else None
        if above and above.page == line.page and line.y0 - above.y1 < (above.y1 - above.y0) / 2:
            cells[-1].append(line)  # the next line of a wrapped cell
        else:
            cells.append([line])
    return [" ".join(line.text for line in cell) for cell in cells], right


def _outside_data_rows(markdown: str, text: str) -> bool:
    """`text` is on no markdown data row: it is in a paragraph or in a header row (the line above
    a `|---|` separator), as the converter writes the first row of a continued table."""
    lines = markdown.split("\n")
    for index, line in enumerate(lines):
        if _normal(text) not in _normal(line) or not line.startswith("|"):
            continue
        is_header = index + 1 < len(lines) and _SEPARATOR_ROW.match(lines[index + 1])
        if not is_header:
            return False
    return True


def test_appendix_a_is_error_messages_per_screen(absence: Built) -> None:
    assert absence.parsed is not None
    page_cells, message_lines = _appendix_columns(_appendix_lines(absence.guide.path))
    errors = _of_type(absence.version.chunks, "error_messages")
    screens = [_normal(str(chunk.metadata["screen"])) for chunk in errors]

    # One chunk per distinct Page value of the PDF table.
    assert sorted(screens) == sorted({_normal(cell) for cell in page_cells})
    assert "define leave types" in screens
    assert all(c.content.startswith(f"Screen: {c.metadata['screen']}\n") for c in errors)
    assert not any("|" in c.content for c in errors)

    # No message lost: each message line of the PDF is inside a chunk line.
    lines = [_normal(line) for c in errors for line in c.content.split("\n")[1:]]
    missing = sum(not any(_normal(m.text) in line for line in lines) for m in message_lines)
    assert missing == 0, "message lines of the PDF missing from the error_messages chunks"

    # A p.144 message that the converter does not write as a table data row is its own line.
    markdown = absence.parsed.pages[143].markdown
    loose = [
        m.text
        for m in message_lines
        if m.page == 144 and m.text.endswith(".") and _outside_data_rows(markdown, m.text)
    ]
    assert loose, "expected a p.144 message outside the table's data rows"
    assert all(_normal(message) in lines for message in loose)


def test_chapter_7_is_table_rows(absence: Built) -> None:
    rows = [
        c for c in _of_type(absence.version.chunks, "table_rows") if CHAPTER_7 in c.heading_path
    ]
    assert len(rows) >= 2
    headers = {tuple(c.content.split("\n")[:2]) for c in rows}
    assert len(headers) == 1, "every chunk repeats the same header row"
    [(header, separator)] = headers
    assert header.count("|") == 5 and separator == "|---|---|---|---|"  # 4 columns after collapse


def _first_cross_reference() -> tuple[str, str] | None:
    """The first guide (by file name) whose PDF text says `Refer to the Document <code>`."""
    for name in sorted(GUIDE_FILES):
        with _opened(GUIDE_FILES[name].path) as doc:
            text = " ".join(" ".join(page.get_text("text") for page in doc).split())
        if match := _LINK.search(text):
            return name, match[1]
    return None


def test_cross_reference_links(builds: Builds) -> None:
    found = _first_cross_reference()
    if found is None:
        pytest.skip("no guide has a 'Refer to the Document' sentence")
    name, code = found
    assert code in {target for target, _ in builds(name).version.links}


# --- every guide (slow) -----------------------------------------------------------------------


def _author_cells(doc: Any) -> list[str]:
    """Author-column cells of the final Change Control table (PyMuPDF tables, from its page on).

    The column runs from the cell whose text starts with `Author` to the table's right edge; rows
    of the following pages (no header repeated) are read in the same column.
    """
    starts = [
        page.number
        for page in doc
        if any(_CHANGE_CONTROL.match(line) for line in page.get_text("text").splitlines())
    ]
    if not starts:
        return []
    cells: list[str] = []
    column: tuple[float, float] | None = None
    for page in doc.pages(starts[-1]):
        words = page.get_text("words")
        for table in page.find_tables().tables:
            for row in table.rows:
                texts = [(box, _words_in(words, box)) for box in row.cells if box]
                header = next((b for b, t in texts if t.casefold().startswith("author")), None)
                if header is not None:
                    column = (header[0] - 2, table.bbox[2] + 2)
                elif column is not None:
                    box = (column[0], row.bbox[1], column[1], row.bbox[3])
                    cells.append(_words_in(words, box))
    return cells


def _words_in(words: list[tuple[Any, ...]], box: tuple[float, float, float, float]) -> str:
    x0, y0, x1, y1 = box
    inside = [w for w in words if x0 <= (w[0] + w[2]) / 2 <= x1 and y0 <= (w[1] + w[3]) / 2 <= y1]
    return " ".join(w[4] for w in sorted(inside, key=lambda w: (w[5], w[6], w[7])))


def _code_line(line: str) -> str | None:
    """A running header/footer line that starts with a guide code, without its `Page N of M`."""
    text = line.strip()
    if not _CODE_START.match(text):
        return None
    return " ".join(_CODE_LINE_TAIL.sub("", text).split())


@dataclass(frozen=True)
class _PdfFacts:
    author_names: frozenset[str]  # whole cells and, for `A & B`, each name alone
    doc_code: str | None  # the most common guide-code line of the running header and footer
    pages: int


def _pdf_facts(path: Path) -> _PdfFacts:
    with _opened(path) as doc:
        cells = {" ".join(cell.split()) for cell in _author_cells(doc) if cell.strip()}
        codes = Counter(
            code
            for page in doc
            for line in page.get_text("text").splitlines()
            if (code := _code_line(line))
        )
        names = cells | {part for cell in cells for part in _NAME_SEPARATORS.split(cell) if part}
        code = codes.most_common(1)[0][0] if codes else None
        return _PdfFacts(frozenset(names), code, doc.page_count)


@pytest.mark.slow
@pytest.mark.parametrize("name", sorted(GUIDE_FILES))
def test_all_guides_parse(builds: Builds, name: str) -> None:
    version = builds(name).version
    assert version.chunks
    assert max(count_tokens(c.embed_text) for c in version.chunks) <= LIMIT


@pytest.mark.slow
@pytest.mark.parametrize("name", sorted(GUIDE_FILES))
def test_no_header_footer_or_revision_text(builds: Builds, name: str) -> None:
    """R8: no running header/footer, revision heading or Change Control Author name in a chunk."""
    pdf = _pdf_facts(GUIDE_FILES[name].path)
    texts = [f"{_normal(c.content)}\n{_normal(c.embed_text)}" for c in builds(name).version.chunks]
    footer = re.compile(rf"\bpage \d+ of {pdf.pages}\b")

    names_found = sum(any(_normal(n) in text for text in texts) for n in pdf.author_names)
    assert names_found == 0, "a chunk holds a name from the Change Control Author column"
    assert sum("change control" in text for text in texts) == 0
    assert sum(bool(footer.search(text)) for text in texts) == 0
    if pdf.doc_code is not None:
        assert sum(_normal(pdf.doc_code) in text for text in texts) == 0
