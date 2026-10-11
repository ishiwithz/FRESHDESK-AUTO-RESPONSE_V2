"""One synthetic guide through the pipeline (FakeAI, FakeParser; images need the test DB)."""

import hashlib
import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psycopg
import pytest

from guide_ingestor.images import ICON_PROMPT, SCREENSHOT_PROMPT, image_hash
from guide_ingestor.naming import GuideFile, parse_guide_file
from guide_ingestor.pdf_parse import ParsedDocument, ParsedPage
from guide_ingestor.pipeline import GuideBuildError, build_guide, build_guide_version
from guide_ingestor.sections import count_tokens
from kb_core.ai import AIFatalError
from kb_core.config import Settings
from kb_core.store import NewChunk
from tests.support.fake_ai import FakeAI
from tests.support.fake_guides import (
    STAFF_NAME,
    FakeParser,
    NoRevisionParser,
    StaleContentsParser,
    sentences,
    standard_body,
    write_guide,
)

type Conn = psycopg.Connection[dict[str, Any]]

LIMIT = 800
PATTERN = re.compile(Settings.model_fields["guide_file_pattern"].default)
CONTEXT_PREFIX = SCREENSHOT_PROMPT.split("{context}")[0]


class WordyAI(FakeAI):
    """Describes every screenshot with `words` words (about one token each)."""

    def __init__(self, words: int) -> None:
        super().__init__()
        self.words = words

    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        super().describe_image(png, context, max_output_tokens=max_output_tokens)
        return " ".join(["grid"] * self.words)


class CountingAI(FakeAI):
    def __init__(self) -> None:
        super().__init__()
        self.embed_calls = 0

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.embed_calls += 1
        return super().embed_texts(texts)


def _settings(tmp_path: Path) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        database_url="postgresql://unused",
        guides_dir=tmp_path / "guides",
        images_dir=tmp_path / "images",
    )


def _guide(tmp_path: Path, body: str, folder: str = "Absence Management") -> GuideFile:
    name = {"Absence Management": "HBS-HRM-ABS-UGD.pdf"}.get(folder, "HBS-HRM-PAY-PHIL-UGD.pdf")
    path = write_guide(tmp_path / "guides" / folder / name, body)
    guide = parse_guide_file(path, tmp_path / "guides", PATTERN)
    assert guide is not None
    return guide


def _build(
    db: Conn, tmp_path: Path, body: str, ai: FakeAI | None = None, parser: FakeParser | None = None
) -> tuple[Any, list[NewChunk], dict[int, list[tuple[str, int]]], list[tuple[str, str | None]]]:
    guide = _guide(tmp_path, body)
    return build_guide_version(
        db,
        ai or FakeAI(),
        parser or FakeParser(),
        guide,
        guide.path.read_bytes(),
        _settings(tmp_path),
    )


def _steps(topic: str, count: int, markers: dict[int, int]) -> str:
    """Numbered steps of about 30 tokens; `markers` puts `[[IMG:3:n]]` after step k."""
    lines = []
    for k in range(1, count + 1):
        lines.append(f"{k}. {sentences(topic, 2)}")
        if k in markers:
            lines.append(f"[[IMG:3:{markers[k]}]]")
    return "\n".join(lines)


def _table(rows: int, marker_row: int | None = None) -> str:
    lines = ["|Parameter|Description|", "|---|---|"]
    for k in range(1, rows + 1):
        cell = sentences(f"parameter {k}", 4)
        if k == marker_row:
            cell += " [[IMG:3:1]]"
        lines.append(f"|Parameter {k}|{cell}|")
    return "\n".join(lines)


# --- document and chunk fields ---------------------------------------------------------------


def test_document_fields_for_a_country_variant(db: Conn, tmp_path: Path) -> None:
    guide = _guide(tmp_path, standard_body("salary"), folder="Payroll - Philippines")
    data = guide.path.read_bytes()
    doc, _, _, _ = build_guide_version(db, FakeAI(), FakeParser(), guide, data, _settings(tmp_path))
    assert (doc.source_type, doc.source_id, doc.module_code) == (
        "guide",
        "HBS-HRM-PAY-PHIL-UGD.pdf",
        "PAY",
    )
    assert doc.title == "Payroll (PHIL)"
    assert doc.content_hash == hashlib.sha256(data).hexdigest()
    assert dict(doc.metadata) == {
        "country": "PHIL",
        "folder": "Payroll - Philippines",
        "document_version": "V 2.5.1",
        "product_version": "Version 10",
        "file": "Payroll - Philippines/HBS-HRM-PAY-PHIL-UGD.pdf",
    }


def test_chunks_carry_section_number_module_path_images_and_links(db: Conn, tmp_path: Path) -> None:
    parser = FakeParser()
    doc, chunks, chunk_images, links = _build(db, tmp_path, standard_body("leave"), parser=parser)

    assert doc.title == "Absence Management"
    assert [c.chunk_index for c in chunks] == [0, 1]
    assert [c.section_number for c in chunks] == ["1", "1.1"]  # R7: the column ...
    assert all("section_number" not in c.metadata for c in chunks)  # ... not the metadata
    assert all(c.module_code == "ABS" and c.chunk_type == "section" for c in chunks)
    assert [c.heading_path for c in chunks] == [
        "PeoplesHR > Absence Management > 1 Overview",
        "PeoplesHR > Absence Management > 1 Overview > 1.1 Applying for leave",
    ]
    for chunk in chunks:
        assert chunk.embed_text == f"{chunk.heading_path}\n{chunk.content}"
        assert (chunk.page_from, chunk.page_to) == (3, 3)
        assert len(chunk.embedding) == 1024
        assert STAFF_NAME not in chunk.content and "Change Control" not in chunk.content
        assert "[[IMG:" not in chunk.content
    digest = image_hash(parser.png("HBS-HRM-ABS-UGD.pdf", 1))
    assert f"[Screenshot: fake description {digest[:8]}]" in chunks[1].content
    assert chunk_images == {1: [(digest, 0)]}
    assert links == [
        (
            "HBS-HRM-SOL",
            "Refer to the Document HBS-HRM-SOL (Eligibility Configurator) for the leave rules.",
        ),
    ]


def test_one_embedding_call_per_guide(db: Conn, tmp_path: Path) -> None:
    ai = CountingAI()
    _, chunks, _, _ = _build(db, tmp_path, standard_body("leave"), ai=ai)
    assert ai.embed_calls == 1
    assert ai.embed_text_inputs == [c.embed_text for c in chunks]


def test_note_box_is_inlined_after_the_table_collapse(db: Conn, tmp_path: Path) -> None:
    note = "**NOTE:** Keep the leave balance up to date before applying."
    body = standard_body("leave") + f"\n|{note}|{note}|\n|---|---|\n"
    _, chunks, _, _ = _build(db, tmp_path, body)
    last = chunks[-1].content
    assert "Note: Keep the leave balance up to date before applying." in last
    assert "|" not in last


def test_error_message_section_becomes_screen_chunks(db: Conn, tmp_path: Path) -> None:
    body = standard_body("leave") + (
        "\n## **8 Appendix**\n\n### 8.1 Error and Information Messages\n\n"
        "|Page|Message|\n|---|---|\n"
        "|Leave Application|Leave balance is not sufficient.<br>Please select a leave type.|\n"
        "||The from date cannot be after the to date.|\n"
        "|Leave Cancellation|The leave is already cancelled.|\n"
    )
    _, chunks, _, _ = _build(db, tmp_path, body)
    errors = [c for c in chunks if c.chunk_type == "error_messages"]
    path = "PeoplesHR > Absence Management > 8 Appendix > 8.1 Error and Information Messages"
    assert [(c.heading_path, c.section_number, dict(c.metadata)) for c in errors] == [
        (f"{path} > Leave Application", "8.1", {"part": 1, "screen": "Leave Application"}),
        (f"{path} > Leave Cancellation", "8.1", {"part": 2, "screen": "Leave Cancellation"}),
    ]
    assert errors[0].content == (
        "Screen: Leave Application\nLeave balance is not sufficient.\n"
        "Please select a leave type.\nThe from date cannot be after the to date."
    )
    assert errors[0].embed_text == f"{errors[0].heading_path}\n{errors[0].content}"


def test_error_message_heading_without_a_table_becomes_error_messages(
    db: Conn, tmp_path: Path
) -> None:
    body = standard_body("leave") + (
        "\n## **4 Error and Information Messages**\n\n"
        "**Page Message**\n\n"
        "Leave balance is not sufficient.\n\n"
        "Please select a leave\ntype.\n\n"
        "[[IMG:3:2]]\n\n"
        "The from date cannot be after the to date.\n"
    )
    ai, parser = FakeAI(), FakeParser()
    _, chunks, _, _ = _build(db, tmp_path, body, ai=ai, parser=parser)
    [error] = [c for c in chunks if c.chunk_type == "error_messages"]
    path = "PeoplesHR > Absence Management > 4 Error and Information Messages"
    assert error.heading_path == f"{path} > Error and Information Messages"
    assert error.content == (
        "Screen: Error and Information Messages\nLeave balance is not sufficient.\n"
        "Please select a leave type.\nThe from date cannot be after the to date."
    )
    assert dict(error.metadata) == {"screen": "Error and Information Messages"}
    sent = [png for png, _ in ai.describe_inputs]
    assert parser.png("HBS-HRM-ABS-UGD.pdf", 2) not in sent  # decision 54


def test_error_message_heading_without_messages_stays_a_section(db: Conn, tmp_path: Path) -> None:
    labels = "\n\n".join(["**Page Message**", "Message"] * 8)
    body = standard_body("leave") + f"\n## **4 Error Messages**\n\n{labels}\n"
    _, chunks, _, _ = _build(db, tmp_path, body)
    [last] = [c for c in chunks if c.section_number == "4"]
    assert last.chunk_type == "section"  # nothing is lost
    assert last.content.count("Message") == 16


# --- vision answers (decision 57) -------------------------------------------------------------


VISION_ANSWERS = {  # by the image number at the end of the fake PNG
    1: "This icon appears to be a pencil that edits the selected record.\nIt is blue.",
    2: '  "Save".\nThe disk saves the form.',
    3: "",
    4: "A leave application form.\n\nIt has a Leave Type list,   a From Date field\nand a Save.",
}


class MessyAI(FakeAI):
    """Vision answers shaped like real ones: multi-line, long, quoted, empty."""

    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        super().describe_image(png, context, max_output_tokens=max_output_tokens)
        return VISION_ANSWERS[int(png.decode().rsplit("-", 1)[1])]


MESSY_BODY = (
    "## **1 Overview**\n\n"
    f"{sentences('leave', 3)}\n\n"
    "1. Click [[IMG:3:1]] to edit the request, [[IMG:3:2]] to save it and [[IMG:3:3]] to close.\n"
    "[[IMG:3:4]]\n"
)
ICONS = {1: (24, 24), 2: (24, 24), 3: (24, 24)}


def test_vision_answers_are_bounded_and_normalised(db: Conn, tmp_path: Path) -> None:
    ai, parser = MessyAI(), FakeParser(sizes=ICONS)
    _, [chunk], chunk_images, _ = _build(db, tmp_path, MESSY_BODY, ai=ai, parser=parser)

    lines = chunk.content.split("\n")
    assert "1. Click [icon] to edit the request, [Save icon] to save it and to close." in lines
    assert (
        "[Screenshot: A leave application form. It has a Leave Type list, a From Date field "
        "and a Save.]"
    ) in lines
    digests = {n: image_hash(parser.png("HBS-HRM-ABS-UGD.pdf", n)) for n in (1, 2, 3, 4)}
    assert chunk_images == {0: [(digests[1], 0), (digests[2], 1), (digests[4], 2)]}

    prompts = [prompt for _, prompt in ai.describe_inputs]
    assert prompts[:3] == [ICON_PROMPT] * 3
    assert prompts[3].startswith(CONTEXT_PREFIX)
    assert "Do not copy personal names, ID numbers, amounts" in prompts[3]
    assert ai.describe_limits == [16, 16, 16, 200]


def test_empty_vision_answer_is_not_cached(db: Conn, tmp_path: Path) -> None:
    parser = FakeParser(sizes=ICONS)
    _build(db, tmp_path, MESSY_BODY, ai=MessyAI(), parser=parser)
    digests = {n: image_hash(parser.png("HBS-HRM-ABS-UGD.pdf", n)) for n in (1, 2, 3, 4)}
    rows = db.execute(
        "SELECT image_hash, description FROM kb_images WHERE image_hash = ANY(%s)",
        (list(digests.values()),),
    ).fetchall()
    stored = {r["image_hash"]: r["description"] for r in rows}
    assert digests[3] not in stored  # no "" cached ...
    assert stored[digests[1]] == VISION_ANSWERS[1]  # ... the others are, as answered

    again = MessyAI()
    _build(db, tmp_path, MESSY_BODY, ai=again, parser=parser)
    assert [png for png, _ in again.describe_inputs] == [parser.png("HBS-HRM-ABS-UGD.pdf", 3)]


class RefusingAI(FakeAI):
    """The vision API refuses image 1 with `status`; the other images are described."""

    def __init__(self, status: int) -> None:
        super().__init__()
        self.status = status

    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        if png.decode().endswith("-1"):
            message = f"OpenAI responses (fake) failed with status {self.status}"
            raise AIFatalError(message, self.status)
        return super().describe_image(png, context, max_output_tokens=max_output_tokens)


REFUSED_BODY = (
    "## **1 Overview**\n\n"
    f"{sentences('leave', 3)}\n\n"
    "1. Click [[IMG:3:1]] to edit the request.\n"
    "[[IMG:3:2]]\n"
)


def test_refused_image_is_skipped_and_counted(
    db: Conn, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    guide = _guide(tmp_path, REFUSED_BODY)
    parser = FakeParser(sizes={1: (24, 24)})
    with caplog.at_level(logging.WARNING, logger="guide_ingestor.images"):
        version = build_guide(
            db, RefusingAI(400), parser, guide, guide.path.read_bytes(), _settings(tmp_path)
        )

    [chunk] = version.chunks
    shot = image_hash(parser.png(guide.source_id, 2))
    refused = image_hash(parser.png(guide.source_id, 1))
    assert "1. Click to edit the request." in chunk.content.splitlines()
    assert f"[Screenshot: fake description {shot[:8]}]" in chunk.content
    assert version.chunk_images == {0: [(shot, 0)]}
    assert version.undescribed_images == 1
    row = db.execute("SELECT 1 FROM kb_images WHERE image_hash = %s", (refused,)).fetchone()
    assert row is None  # nothing cached: a later build asks again
    [record] = [r for r in caplog.records if r.getMessage() == "image not described"]
    fields = record.__dict__
    assert (fields["file"], fields["image_hash"], fields["kind"]) == (
        "HBS-HRM-ABS-UGD.pdf",
        refused,
        "icon",
    )
    assert fields["detail"] == "OpenAI responses (fake) failed with status 400"


@pytest.mark.parametrize("status", [401, 403, 404])
def test_other_fatal_vision_errors_still_fail_the_guide(
    db: Conn, tmp_path: Path, status: int
) -> None:
    with pytest.raises(AIFatalError, match=f"status {status}"):
        _build(db, tmp_path, REFUSED_BODY, ai=RefusingAI(status), parser=FakeParser())


# --- images (R22) -----------------------------------------------------------------------------


def test_marker_context_is_the_section_text_around_it(db: Conn, tmp_path: Path) -> None:
    before = " ".join(f"alpha{i}" for i in range(200))
    after = " ".join(f"omega{i}" for i in range(200))
    body = (
        "## **1 Overview**\n\n"
        f"{before} [[IMG:3:2]] {before}\n\n[[IMG:3:1]]\n\n{after} [[IMG:3:3]] {after}\n"
    )
    ai = FakeAI()
    parser = FakeParser()
    _build(db, tmp_path, body, ai=ai, parser=parser)
    sent = {png: prompt for png, prompt in ai.describe_inputs}
    context = sent[parser.png("HBS-HRM-ABS-UGD.pdf", 1)].removeprefix(CONTEXT_PREFIX)
    assert 590 <= len(context) <= 600
    assert "[[IMG:" not in context  # other markers removed
    assert "alpha199 omega0 omega1" in context  # the text right around the marker ...
    assert "alpha175" in context and "omega25" in context  # ... about half on each side
    assert "alpha120" not in context and "omega80" not in context


def test_screenshot_descriptions_never_push_a_chunk_over_the_limit(
    db: Conn, tmp_path: Path
) -> None:
    body = "## **1 Overview**\n\n" + _steps("leave", 22, {6: 1, 16: 2}) + "\n"
    path = "PeoplesHR > Absence Management > 1 Overview"
    raw = count_tokens(f"{path}\n{body}")
    assert raw < LIMIT < raw + 2 * 250  # one chunk before images, over the limit after
    ai = WordyAI(250)
    _, chunks, chunk_images, _ = _build(db, tmp_path, body, ai=ai)

    assert len(chunks) >= 2
    assert all(count_tokens(c.embed_text) <= LIMIT for c in chunks)
    described = [i for i, c in enumerate(chunks) if "[Screenshot: grid" in c.content]
    assert sum(chunks[i].content.count("[Screenshot: grid") for i in described) == 2
    assert sorted(chunk_images) == described
    for index in described:
        assert [position for _, position in chunk_images[index]] == list(
            range(chunks[index].content.count("[Screenshot:"))
        )
    joined = "\n".join(c.content for c in chunks)
    for k in range(1, 23):  # every step kept, none cut
        assert len(re.findall(rf"(?m)^{k}\. The leave screen", joined)) == 1
    assert [dict(c.metadata) for c in chunks] == [{"part": n} for n in range(1, len(chunks) + 1)]


def test_table_rows_with_screenshots_stay_under_the_limit(db: Conn, tmp_path: Path) -> None:
    body = "## **2 Parameters**\n\n" + _table(25, marker_row=3) + "\n"
    ai = WordyAI(300)
    _, chunks, chunk_images, _ = _build(db, tmp_path, body, ai=ai)
    assert {c.chunk_type for c in chunks} == {"table_rows"}
    assert all(count_tokens(c.embed_text) <= LIMIT for c in chunks)
    assert all(c.content.startswith("|Parameter|Description|\n|---|---|\n") for c in chunks)
    with_image = [i for i, c in enumerate(chunks) if "[Screenshot: grid" in c.content]
    assert len(with_image) == 1 and list(chunk_images) == with_image
    joined = "\n".join(c.content for c in chunks)
    assert all(joined.count(f"|Parameter {k}|") == 1 for k in range(1, 26))


def test_unsplittable_description_is_stored_and_logged_once(
    db: Conn, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    guide = _guide(tmp_path, standard_body("leave"))
    with caplog.at_level(logging.WARNING, logger="guide_ingestor.pipeline"):
        version = build_guide(
            db, WordyAI(900), FakeParser(), guide, guide.path.read_bytes(), _settings(tmp_path)
        )
    big = [c for c in version.chunks if count_tokens(c.embed_text) > LIMIT]
    assert len(big) == 1 and "[Screenshot: grid" in big[0].content
    assert version.oversized == 1
    records = [r for r in caplog.records if r.getMessage() == "oversized chunk"]
    assert len(records) == 1
    fields = records[0].__dict__
    assert fields["file"] == "HBS-HRM-ABS-UGD.pdf"
    assert fields["heading_path"] == big[0].heading_path
    assert fields["tokens"] == count_tokens(big[0].embed_text)


def test_piece_empty_after_image_removal_is_dropped(db: Conn, tmp_path: Path) -> None:
    body = "## **2 Parameters**\n\n[[IMG:3:1]]\n\n" + _table(25) + "\n"
    parser = FakeParser(sizes={1: (10, 10)})  # decorative: removed without text
    _, chunks, chunk_images, _ = _build(db, tmp_path, body, parser=parser)
    assert chunks and all(c.chunk_type == "table_rows" for c in chunks)
    assert all(c.content.strip() for c in chunks)
    assert chunk_images == {}


def test_images_no_chunk_shows_are_not_described(db: Conn, tmp_path: Path) -> None:
    body = standard_body("leave") + "\n## **2 Screens**\n\n[[IMG:3:2]]\n"  # heading-only section
    ai = FakeAI()
    parser = FakeParser()
    _, chunks, _, _ = _build(db, tmp_path, body, ai=ai, parser=parser)
    assert [png for png, _ in ai.describe_inputs] == [parser.png("HBS-HRM-ABS-UGD.pdf", 1)]
    assert all(c.section_number != "2" for c in chunks)


def test_unplaced_images_are_reported(db: Conn, tmp_path: Path) -> None:
    guide = _guide(tmp_path, standard_body("leave"))
    version = build_guide(
        db,
        FakeAI(),
        FakeParser(unplaced_images=3),
        guide,
        guide.path.read_bytes(),
        _settings(tmp_path),
    )
    assert (version.unplaced_images, version.oversized) == (3, 0)


# --- body range signal (decision 59) ----------------------------------------------------------


def _body_record(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    [record] = [r for r in caplog.records if r.getMessage() == "guide body"]
    return record


def test_body_range_is_logged_once_per_guide(
    db: Conn, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    guide = _guide(tmp_path, standard_body("leave"))
    with caplog.at_level(logging.INFO, logger="guide_ingestor.pipeline"):
        version = build_guide(
            db, FakeAI(), FakeParser(), guide, guide.path.read_bytes(), _settings(tmp_path)
        )
    record = _body_record(caplog)
    assert record.levelno == logging.INFO
    fields = record.__dict__
    assert (fields["file"], fields["first_page"], fields["last_page"]) == (guide.source_id, 3, 3)
    assert fields["cut_heading"] == "## Change Control"
    assert (fields["start_from_contents"], fields["contents_entries"]) == (True, 2)
    assert (version.no_revision_cut, version.no_contents_start) == (False, False)


@pytest.mark.parametrize(
    ("parser", "flags"),
    [(NoRevisionParser(), (True, False)), (StaleContentsParser(), (False, True))],
)
def test_missing_revision_cut_or_contents_start_is_a_warning(
    db: Conn,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    parser: FakeParser,
    flags: tuple[bool, bool],
) -> None:
    guide = _guide(tmp_path, standard_body("leave"))
    with caplog.at_level(logging.INFO, logger="guide_ingestor.pipeline"):
        version = build_guide(
            db, FakeAI(), parser, guide, guide.path.read_bytes(), _settings(tmp_path)
        )
    assert version.chunks  # the guide is not failed
    assert (version.no_revision_cut, version.no_contents_start) == flags
    record = _body_record(caplog)
    assert record.levelno == logging.WARNING
    assert (record.__dict__["cut_heading"] is None) is flags[0]
    assert record.__dict__["start_from_contents"] is not flags[1]


# --- guides without content -------------------------------------------------------------------


class HeadingFreeParser(FakeParser):
    """A cover and one page of plain text: no heading anywhere."""

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        text = "Plain words only, with no heading anywhere on the page."
        return ParsedDocument(
            pages=(ParsedPage(1, "Cover", "Cover", ()), ParsedPage(2, text, text, ()))
        )


@pytest.mark.parametrize(
    ("parser", "message"),
    [(FakeParser(), "produced no chunks"), (HeadingFreeParser(), "no body found")],
)
def test_guide_without_content_fails_without_ai_calls(
    db: Conn, tmp_path: Path, parser: FakeParser, message: str
) -> None:
    ai = FakeAI()
    with pytest.raises(GuideBuildError, match=message):
        _build(db, tmp_path, "## **1 Overview**\n\nToo short.\n", ai=ai, parser=parser)
    assert ai.call_count == 0
