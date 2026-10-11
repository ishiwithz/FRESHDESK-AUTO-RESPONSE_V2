"""One guide PDF -> one document version: chunks with image text, chunk images, document links.

The order is fixed (R2, R21, R22): parse -> the guide's code -> printed contents -> body pages
(cleaned and cut) -> sections -> each section body prepared (lossless table collapse, then NOTE
boxes inline) -> `section_kind` -> error-message chunks, table-row chunks plus the text outside the
table, or split pieces, all still holding image markers -> images classified and described once per
guide -> markers swapped for their text, and a chunk the image text pushes over the token limit is
split again with a smaller budget -> one embedding call for the whole guide.

Nothing is written here except image files and `kb_images` rows (a cache shared by all guides);
the caller publishes the version.
"""

import hashlib
import logging
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Literal

from guide_ingestor.images import (
    CONTEXT_CHARS,
    ResolvedImage,
    apply_images,
    image_hash,
    resolve_images,
)
from guide_ingestor.naming import GuideFile
from guide_ingestor.outline import (
    BodyRange,
    TocEntry,
    body_pages,
    doc_code_from_pages,
    document_versions,
    find_body,
    parse_printed_toc,
)
from guide_ingestor.pdf_parse import ParsedDocument, PdfParser
from guide_ingestor.sections import (
    Section,
    build_sections,
    count_tokens,
    find_document_links,
    inline_note_tables,
    split_section,
)
from guide_ingestor.tables import (
    error_message_chunks,
    normalise_table_blocks,
    section_kind,
    table_row_chunks,
    text_outside_table,
)
from kb_core.ai import AIClient
from kb_core.config import Settings
from kb_core.store import Conn, NewChunk, NewDocument

log = logging.getLogger(__name__)

MIN_RESPLIT_TOKENS = 100  # R22: the smallest budget a chunk is split again with
CUT_HEADING_CHARS = 80  # of the revision-history line in the body log line

_MARKER = re.compile(r"\[\[IMG:\d+:\d+\]\]")

type ChunkType = Literal["section", "error_messages", "table_rows"]
type Resplit = Callable[[str, int], list[str]]  # (text with markers, token budget) -> texts
type ChunkImages = dict[int, list[tuple[str, int]]]
type DocumentLinks = list[tuple[str, str | None]]


class GuideBuildError(ValueError):
    """The guide has no usable content; the message names the guide, never its text."""


@dataclass(frozen=True)
class GuideVersion:
    document: NewDocument
    chunks: list[NewChunk]
    chunk_images: ChunkImages  # chunk index -> (image hash, position)
    links: DocumentLinks  # (target code, link text)
    oversized: int  # chunks stored over the token limit (an unsplittable message, row or image)
    unplaced_images: int  # images the converter dropped (`ParsedDocument.unplaced_images`)
    undescribed_images: int  # shown images left without text: refused or empty answer
    no_revision_cut: bool = False  # the body runs to the last page: no revision history found
    no_contents_start: bool = False  # the contents list's first heading was not found


@dataclass(frozen=True)
class _Draft:
    """A chunk whose image markers are not yet swapped for text."""

    section: Section
    chunk_type: ChunkType
    heading_path: str
    text: str
    screen: str | None
    resplit: Resplit


@dataclass(frozen=True)
class _Final:
    draft: _Draft
    text: str  # images expanded
    images: list[tuple[str, int]]  # (image hash, position) of the images in `text`
    tokens: int  # of the embed text


def build_guide(
    conn: Conn,
    ai: AIClient,
    parser: PdfParser,
    guide: GuideFile,
    data: bytes,
    settings: Settings,
) -> GuideVersion:
    """Everything one guide's new version needs; raises on any failure (decision 47)."""
    parsed = parser.parse(data, guide.source_id)
    doc_code = doc_code_from_pages(parsed)
    toc = parse_printed_toc(parsed)
    body = _body(parsed, toc, guide)
    _log_body(body, toc, guide)
    pages = body_pages(parsed, body, doc_code)
    sections = [_prepared(s) for s in build_sections(pages, toc, guide.module_name)]
    limit = settings.max_chunk_tokens
    drafts = [draft for section in sections for draft in _drafts(section, limit)]
    resolved = resolve_images(
        conn,
        ai,
        _images_in_use(parsed, drafts),
        _contexts(sections),
        settings.images_dir,
        settings.vision_model,
        source_id=guide.source_id,
    )
    finals = [final for draft in drafts for final in _fit(draft, draft.text, resolved, limit)]
    finals = [final for final in finals if final.text.strip()]  # never an empty embed text
    if not finals:
        raise GuideBuildError(f"{guide.source_id}: the guide produced no chunks")
    oversized = _log_oversized(finals, limit, guide)
    vectors = ai.embed_texts([_embed_text(f.draft.heading_path, f.text) for f in finals])
    chunks = [
        _chunk(index, final, vector, part, guide)
        for index, (final, vector, part) in enumerate(
            zip(finals, vectors, _parts(finals), strict=True)
        )
    ]
    return GuideVersion(
        document=_document(parsed, guide, data),
        chunks=chunks,
        chunk_images={index: final.images for index, final in enumerate(finals) if final.images},
        links=_links(pages),
        oversized=oversized,
        unplaced_images=parsed.unplaced_images,
        undescribed_images=_undescribed(resolved),
        no_revision_cut=body.cut_heading is None,
        no_contents_start=_contents_start_missed(body, toc),
    )


def build_guide_version(
    conn: Conn,
    ai: AIClient,
    parser: PdfParser,
    guide: GuideFile,
    data: bytes,
    settings: Settings,
) -> tuple[NewDocument, list[NewChunk], ChunkImages, DocumentLinks]:
    """`build_guide` as the arguments of `publish_version`: document, chunks, images, links."""
    version = build_guide(conn, ai, parser, guide, data, settings)
    return version.document, version.chunks, version.chunk_images, version.links


# --- sections to drafts -----------------------------------------------------------------------


def _body(parsed: ParsedDocument, toc: list[TocEntry], guide: GuideFile) -> BodyRange:
    try:
        return find_body(parsed, toc)
    except ValueError as exc:
        raise GuideBuildError(f"{guide.source_id}: {exc}") from exc


def _contents_start_missed(body: BodyRange, toc: Sequence[TocEntry]) -> bool:
    """The guide has a contents list but its first entry's heading was not found (the body then
    starts at the first markdown heading after the front matter)."""
    return bool(toc) and not body.start_from_contents


def _log_body(body: BodyRange, toc: Sequence[TocEntry], guide: GuideFile) -> None:
    """One line per guide: where its body is and what ended it (decision 59). WARNING when no
    revision history cut the body (its staff names could reach the chunks) or the contents
    list's first heading was not found."""
    suspect = body.cut_heading is None or _contents_start_missed(body, toc)
    log.log(
        logging.WARNING if suspect else logging.INFO,
        "guide body",
        extra={
            "file": guide.source_id,
            "first_page": body.first_page,
            "last_page": body.last_page,
            "cut_heading": body.cut_heading[:CUT_HEADING_CHARS] if body.cut_heading else None,
            "start_from_contents": body.start_from_contents,
            "contents_entries": len(toc),
        },
    )


def _prepared(section: Section) -> Section:
    """Tables collapsed first, so merged-cell NOTE boxes are single cells when they are inlined."""
    return replace(section, body=inline_note_tables(normalise_table_blocks(section.body)))


def _drafts(section: Section, limit: int) -> list[_Draft]:
    kind = section_kind(section, limit)
    if kind == "error_messages" and (errors := error_message_chunks(section, limit)):
        return [
            _Draft(section, "error_messages", c.heading_path, c.text, c.screen, _whole)
            for c in errors
        ]  # an error-message section that yields no message stays an ordinary section
    if kind == "table_rows":
        outside = text_outside_table(section)
        rows = [
            _Draft(section, "table_rows", c.heading_path, c.text, None, partial(_rows, section))
            for c in table_row_chunks(section, limit)
        ]
        return (_pieces(outside, limit) if outside is not None else []) + rows
    return _pieces(section, limit)


def _pieces(section: Section, limit: int) -> list[_Draft]:
    resplit = partial(_split, section)
    return [
        _Draft(section, "section", section.heading_path, piece.text, None, resplit)
        for piece in split_section(section, limit)
    ]


def _split(section: Section, text: str, budget: int) -> list[str]:
    return [piece.text for piece in split_section(replace(section, body=text), budget)]


def _rows(section: Section, text: str, budget: int) -> list[str]:
    return [chunk.text for chunk in table_row_chunks(replace(section, body=text), budget)]


def _whole(text: str, budget: int) -> list[str]:
    return [text]


# --- images -----------------------------------------------------------------------------------


def _plain(text: str) -> str:
    return " ".join(_MARKER.sub(" ", text).split())


def _context(body: str, start: int, end: int) -> str:
    """Up to `CONTEXT_CHARS` of section text around a marker, about half on each side."""
    before, after = _plain(body[:start]), _plain(body[end:])
    take_after = min(len(after), max(CONTEXT_CHARS // 2, CONTEXT_CHARS - len(before)))
    take_before = min(len(before), CONTEXT_CHARS - take_after)
    parts = (before[len(before) - take_before :], after[:take_after])
    return " ".join(part for part in parts if part)[:CONTEXT_CHARS]


def _contexts(sections: Sequence[Section]) -> dict[str, str]:
    return {
        match[0]: _context(section.body, match.start(), match.end())
        for section in sections
        for match in _MARKER.finditer(section.body)
    }


def _images_in_use(parsed: ParsedDocument, drafts: Sequence[_Draft]) -> ParsedDocument:
    """The document with only the images some chunk shows, and every copy of them.

    An image that no chunk shows (front matter, heading-only sections) is never described. All
    copies of a shown image stay, so the decorative rules (page 1, three or more pages) see the
    same pages as in the whole guide.
    """
    shown = {marker for draft in drafts for marker in _MARKER.findall(draft.text)}
    images = [image for page in parsed.pages for image in page.images]
    hashes = {image_hash(image.png) for image in images if image.marker in shown}
    pages = tuple(
        replace(page, images=tuple(i for i in page.images if image_hash(i.png) in hashes))
        for page in parsed.pages
    )
    return replace(parsed, pages=pages)


def _undescribed(resolved: dict[str, ResolvedImage]) -> int:
    """Distinct images some chunk shows that have no text (decisions 57, 58)."""
    return len(
        {r.image_hash for r in resolved.values() if r.kind != "decorative" and not r.replacement}
    )


def _embed_text(heading_path: str, text: str) -> str:
    return f"{heading_path}\n{text}"


def _fit(draft: _Draft, text: str, resolved: dict[str, ResolvedImage], limit: int) -> list[_Final]:
    """The text with its images expanded, split again while the image text pushes it over the
    limit (R22): the budget is the limit less the tokens the images added, at least
    `MIN_RESPLIT_TOKENS`. A text that cannot be split further is kept whole (oversized)."""
    expanded, images = apply_images(text, resolved)
    tokens = count_tokens(_embed_text(draft.heading_path, expanded))
    if tokens <= limit:
        return [_Final(draft, expanded, images, tokens)]
    raw = count_tokens(_embed_text(draft.heading_path, text))
    budget = max(limit - (tokens - raw), MIN_RESPLIT_TOKENS)
    fits_path = count_tokens(draft.heading_path + "\n") < budget
    parts = draft.resplit(text, budget) if fits_path else []
    if len(parts) < 2 or any(len(part) >= len(text) for part in parts):
        return [_Final(draft, expanded, images, tokens)]
    return [final for part in parts for final in _fit(draft, part, resolved, limit)]


# --- chunks and the document ------------------------------------------------------------------


def _log_oversized(finals: Sequence[_Final], limit: int, guide: GuideFile) -> int:
    count = 0
    for final in finals:
        if final.tokens > limit:
            count += 1
            log.warning(
                "oversized chunk",
                extra={
                    "file": guide.source_id,
                    "heading_path": final.draft.heading_path,
                    "tokens": final.tokens,
                },
            )
    return count


def _parts(finals: Sequence[_Final]) -> Iterator[int | None]:
    """Position of each chunk among its section's chunks; None when the section has one."""
    runs: list[list[_Final]] = []
    for final in finals:
        if runs and runs[-1][-1].draft.section.heading_path == final.draft.section.heading_path:
            runs[-1].append(final)
        else:
            runs.append([final])
    for run in runs:
        yield from (range(1, len(run) + 1) if len(run) > 1 else [None])


def _chunk(
    index: int, final: _Final, vector: list[float], part: int | None, guide: GuideFile
) -> NewChunk:
    draft = final.draft
    metadata: dict[str, str | int] = {}
    if part is not None:
        metadata["part"] = part
    if draft.screen is not None:
        metadata["screen"] = draft.screen
    return NewChunk(
        chunk_index=index,
        chunk_type=draft.chunk_type,
        embed_text=_embed_text(draft.heading_path, final.text),
        content=final.text,
        embedding=vector,
        heading_path=draft.heading_path,
        section_number=draft.section.number,
        page_from=draft.section.page_from,
        page_to=draft.section.page_to,
        module_code=guide.module_code,
        metadata=metadata,
    )


def _title(guide: GuideFile) -> str:
    return f"{guide.module_name} ({guide.country})" if guide.country else guide.module_name


def _document(parsed: ParsedDocument, guide: GuideFile, data: bytes) -> NewDocument:
    versions = document_versions(parsed)
    return NewDocument(
        source_type="guide",
        source_id=guide.source_id,
        title=_title(guide),
        content_hash=hashlib.sha256(data).hexdigest(),
        module_code=guide.module_code,
        metadata={
            "country": guide.country,
            "folder": guide.folder,
            "document_version": versions.get("document_version"),
            "product_version": versions.get("product_version"),
            "file": f"{guide.folder}/{guide.source_id}" if guide.folder else guide.source_id,
        },
    )


def _links(pages: Sequence[tuple[int, str]]) -> DocumentLinks:
    """Cross references anywhere in the body, NOTE boxes included (spec §4.3 rule 6)."""
    body = inline_note_tables(normalise_table_blocks("\n\n".join(md for _, md in pages)))
    links: DocumentLinks = [(code, text) for code, text in find_document_links(body)]
    return links
