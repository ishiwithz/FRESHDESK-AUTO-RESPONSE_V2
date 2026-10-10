"""Where a guide's real content is: page cleaning, printed contents, body range, versions.

Pure functions over `ParsedDocument` (spec §4.2). They drop the cover, copyright page, feedback
page, contents and list of figures at the front and the revision history ("Change Control", whose
Author column holds staff names) at the back, and strip the running header and footer.

Headings are confirmed by the printed table of contents, not by `#` (decision 48): the converter
writes the same heading as `## **2 Title**`, as a bold-only `**2.3.1** **Title**` line, or not at
all, and numbered list steps start with the same numbers. `heading_match` is that rule; the
section builder (Task 5) reuses it.
"""

import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

from guide_ingestor.pdf_parse import ParsedDocument

_RULE = re.compile(r"^[\s_]*_[\s_]*$")  # underscores and whitespace only, at least one underscore
_FENCE = re.compile(r"^\s*```[\w+-]*\s*$")
_LIST_NUMBER = re.compile(r"^(\s*)(?:_(\d+)\._|\*\*(\d+)\.\*\*)(?=\s)")
_PAGE_FOOTER = re.compile(r"^page\s+\d+\s+of\s+\d+$", re.IGNORECASE)
_CONFIDENTIAL = re.compile(r"^external\s*\|\s*confidential$", re.IGNORECASE)
_BLANK_RUNS = re.compile(r"\n{3,}")
_DOC_CODE = re.compile(r"^(?P<prefix>HRM-HBS|HBS-HRM)-(?P<rest>\S+)")
_CODE_PREFIXES = ("HRM-HBS", "HBS-HRM")

_NUMBER = r"\d+(?:\.\d+)*"
_NUMBER_ONLY = re.compile(rf"^{_NUMBER}\s*$")
_NUMBER_PREFIX = re.compile(rf"^(?P<number>{_NUMBER})\s+(?P<title>\S.*)$")
_LEADER_LINE = re.compile(r"^(?P<title>\S.*?)\s*(?:\.\s*){2,}(?P<page>\d+)\s*$")
_FIGURE_LINE = re.compile(r"^(?:Figure|Table)\s+\d", re.IGNORECASE)
_TOC_HEADINGS = frozenset({"table of contents", "contents"})
_FIGURE_LIST_HEADINGS = frozenset(
    {"table of figures", "list of figures", "table of tables", "list of tables"}
)

_MARKDOWN_HEADING = re.compile(r"^#{1,6}\s+(?P<title>\S.*)$")
_NOT_BODY_HEADINGS = frozenset({"your feedback", "table of contents", "contents", "copyright"})
_REVISION_HEADINGS = frozenset(
    {
        "change control",
        "revision history",
        "document history",
        "document change history",
        "change history",
    }
)
_NUMBERED_LINE = re.compile(rf"^(?P<number>{_NUMBER})(?P<dot>\.?)\s+(?P<rest>\S.*)$")
_TITLE_WORDS_COMPARED = 4

_DOCUMENT_VERSION = re.compile(r"\bV\s?\d+(?:\.\d+)+\b")
_PRODUCT_VERSION = re.compile(r"\bVersion\s+\d+(?:\.\d+)*\b")
_SENTENCE_VERSION = re.compile(r"\bversion of this document is\s+(\d+(?:\.\d+)+)\b", re.IGNORECASE)

# Task 6 replaces this with `kb_core.text.normalise_typography`.
_TYPOGRAPHY = {
    0x2018: "'",  # curly single quotes
    0x2019: "'",
    0x201C: '"',  # curly double quotes
    0x201D: '"',
    0x2010: "-",  # hyphen, non-breaking hyphen, en dash, em dash, minus sign
    0x2011: "-",
    0x2013: "-",
    0x2014: "-",
    0x2212: "-",
    0x00A0: " ",  # no-break space
    0x2026: "...",  # ellipsis
}
_MARKUP = str.maketrans("", "", "#*_`|")


@dataclass(frozen=True)
class TocEntry:
    number: str | None  # None in a contents list without section numbers
    title: str
    level: int  # number of dot-separated parts of `number`; 1 without a number


@dataclass(frozen=True)
class BodyRange:
    first_page: int
    last_page: int
    cut_heading: str | None  # the revision-history line that ends the body, if any
    first_heading: str | None  # the line the body starts at on `first_page`


@dataclass(frozen=True)
class _Start:
    index: int  # position in `doc.pages`
    line: int  # line in the cleaned markdown of that page
    text: str


# --- text helpers -----------------------------------------------------------------------------


def _bare(line: str) -> str:
    """The line without surrounding whitespace and the emphasis/heading marks around it."""
    return line.strip(" \t_*#")


def _norm(text: str) -> str:
    """Comparison form: typography straightened, markup removed, lower case, one space."""
    straight = text.translate(_TYPOGRAPHY).translate(_MARKUP)
    return " ".join(straight.casefold().split())


def _code_variants(doc_code: str) -> tuple[str, ...]:
    match = _DOC_CODE.match(doc_code)
    if match is None:
        return (doc_code.casefold(),)
    return tuple(f"{prefix}-{match['rest']}".casefold() for prefix in _CODE_PREFIXES)


def _is_furniture(line: str, codes: tuple[str, ...]) -> bool:
    if _RULE.match(line):
        return True
    bare = _bare(line)
    if _PAGE_FOOTER.match(bare) or _CONFIDENTIAL.match(bare):
        return True
    return bare.casefold().startswith(codes) if codes else False


def _unwrap_list_number(line: str) -> str:
    return _LIST_NUMBER.sub(lambda m: f"{m[1]}{m[2] or m[3]}.", line)


def clean_markdown(markdown: str, doc_code: str | None) -> str:
    """Page markdown without running header/footer, code fences or emphasised list numbers."""
    codes = _code_variants(doc_code) if doc_code else ()
    kept = [
        _unwrap_list_number(line) if line.strip() else ""
        for line in markdown.splitlines()
        if not _is_furniture(line, codes) and not _FENCE.match(line)
    ]
    return _BLANK_RUNS.sub("\n\n", "\n".join(kept)).strip("\n")


def _code_in_header(text: str) -> str | None:
    """The doc code if the first line that is not blank or a rule starts with one."""
    for line in text.splitlines():
        if line.strip() and not _RULE.match(line):
            match = _DOC_CODE.match(_bare(line))
            return match[0] if match else None
    return None


def doc_code_from_pages(doc: ParsedDocument) -> str | None:
    """The guide's own code (e.g. HRM-HBS-ABS-UGD), read from the header of pages 2 to 4.

    The plain page text keeps the running header; the converter's markdown may have dropped it.
    """
    found: Counter[str] = Counter()
    for page in doc.pages[1:4]:
        if code := _code_in_header(page.text) or _code_in_header(page.markdown):
            found[code] += 1
    return found.most_common(1)[0][0] if found else None


# --- printed table of contents ----------------------------------------------------------------


def _toc_range(doc: ParsedDocument) -> range:
    """Positions of the page headed `Table of Contents`/`Contents` and the entry pages after it."""
    start = next(
        (
            index
            for index, page in enumerate(doc.pages)
            if index > 0 and any(_norm(line) in _TOC_HEADINGS for line in page.text.splitlines())
        ),
        None,
    )
    if start is None:
        return range(0)
    end = start + 1
    while end < len(doc.pages) and any(
        _LEADER_LINE.match(line.strip()) for line in doc.pages[end].text.splitlines()
    ):
        end += 1
    return range(start, end)


def _entry(title_line: str, pending_number: str | None) -> TocEntry | None:
    match = _LEADER_LINE.match(title_line)
    if match is None:
        return None
    title = match["title"].strip()
    number = pending_number
    if number is None and (prefixed := _NUMBER_PREFIX.match(title)):
        number, title = prefixed["number"], prefixed["title"].strip()
    level = len(number.split(".")) if number else 1
    return TocEntry(number, title, level)


def parse_printed_toc(doc: ParsedDocument) -> list[TocEntry]:
    """Entries of the printed contents list, from the plain text of its pages (decision 48).

    Three line shapes can be mixed: a number line followed by `Title ..... page`,
    `1.1 Title ..... page`, and `Title ..... page` without a number. Figure/table lists are
    ignored.
    """
    entries: list[TocEntry] = []
    pending: str | None = None
    for position in _toc_range(doc):
        for raw in doc.pages[position].text.splitlines():
            line = raw.strip()
            if not line:
                continue
            if _norm(line) in _FIGURE_LIST_HEADINGS:
                return entries
            if _NUMBER_ONLY.match(line):
                pending = line
                continue
            entry = None if _FIGURE_LINE.match(line) else _entry(line, pending)
            pending = None
            if entry is not None:
                entries.append(entry)
    return entries


# --- headings confirmed by the contents list --------------------------------------------------


@dataclass(frozen=True)
class _TocIndex:
    by_number: dict[str, tuple[TocEntry, list[str]]]
    by_title: dict[str, TocEntry]


@lru_cache(maxsize=8)
def _toc_index(toc: tuple[TocEntry, ...]) -> _TocIndex:
    by_number: dict[str, tuple[TocEntry, list[str]]] = {}
    by_title: dict[str, TocEntry] = {}
    for entry in toc:
        title = _norm(entry.title)
        if entry.number is None:
            by_title.setdefault(title, entry)
        elif title:
            by_number.setdefault(entry.number, (entry, title.split()))
    return _TocIndex(by_number, by_title)


def heading_match(line: str, toc: list[TocEntry]) -> TocEntry | None:
    """The contents entry this markdown line is the heading of, or None (decision 48).

    Numbered entry N: the line starts with N and a space and the first four words of the title
    follow; in the list form `1. ...` the rest must equal the whole title, so list steps such as
    `1. Overview of the screen` never qualify. Unnumbered entry: the whole line equals the title.
    `#` and emphasis are ignored.
    """
    text = _norm(line)
    if not text:
        return None
    index = _toc_index(tuple(toc))
    match = _NUMBERED_LINE.match(text)
    if match and match["number"] in index.by_number:
        entry, words = index.by_number[match["number"]]
        rest = match["rest"].split()
        if match["dot"]:  # list form `1. ...`: the whole title, nothing more
            if rest == words:
                return entry
        else:
            compared = min(_TITLE_WORDS_COMPARED, len(words))
            if rest[:compared] == words[:compared]:
                return entry
    return index.by_title.get(text)


# --- body range -------------------------------------------------------------------------------


def _is_revision_line(line: str) -> bool:
    return re.sub(r"[#*|]", "", line).strip().casefold() in _REVISION_HEADINGS


def _revision_index(lines: list[str], begin: int) -> int | None:
    return next((i for i in range(begin, len(lines)) if _is_revision_line(lines[i])), None)


def _first_heading_start(pages: list[list[str]], first: int) -> _Start | None:
    for index in range(first, len(pages)):
        for number, line in enumerate(pages[index]):
            match = _MARKDOWN_HEADING.match(line.strip())
            if match and _norm(match["title"]) not in _NOT_BODY_HEADINGS:
                return _Start(index, number, line.strip())
    return None


def _toc_start(pages: list[list[str]], first: int, toc: list[TocEntry]) -> _Start | None:
    for index in range(first, len(pages)):
        for number, line in enumerate(pages[index]):
            if heading_match(line, toc[:1]) is not None:
                return _Start(index, number, line.strip())
    return None


def _last_page_index(pages: list[list[str]], start: _Start) -> tuple[int, str | None]:
    for index in range(start.index, len(pages)):
        lines = pages[index]
        first_line = start.line + 1 if index == start.index else 0
        cut = _revision_index(lines, first_line)
        if cut is None:
            continue
        before = lines[first_line - 1 if index == start.index else 0 : cut]
        has_content = any(line.strip() for line in before)
        return (index if has_content else index - 1), lines[cut].strip()
    return len(pages) - 1, None


def find_body(doc: ParsedDocument, toc: list[TocEntry]) -> BodyRange:
    """First and last page of the guide's content (decision 48).

    The body starts at the heading of `toc[0]` after the contents pages; without a contents list
    (or when that heading is not found) at the first markdown heading after the front matter. It
    ends before the first revision-history line, or at the last page.
    """
    code = doc_code_from_pages(doc)
    pages = [clean_markdown(page.markdown, code).split("\n") for page in doc.pages]
    toc_range = _toc_range(doc)
    first = toc_range.stop if toc_range else 1  # the cover is page 1
    start = _toc_start(pages, first, toc) if toc else None
    if start is None:
        start = _first_heading_start(pages, first)
    if start is None:
        raise ValueError("no body found: the guide has no heading after its front matter")
    last, cut_heading = _last_page_index(pages, start)
    return BodyRange(
        first_page=doc.pages[start.index].number,
        last_page=doc.pages[last].number,
        cut_heading=cut_heading,
        first_heading=start.text,
    )


def body_pages(doc: ParsedDocument, body: BodyRange, doc_code: str | None) -> list[tuple[int, str]]:
    """(page number, cleaned markdown) of the body: from its first heading to the revision line."""
    result: list[tuple[int, str]] = []
    for page in doc.pages:
        if not body.first_page <= page.number <= body.last_page:
            continue
        lines = clean_markdown(page.markdown, doc_code).split("\n")
        begin, search_from = 0, 0
        if page.number == body.first_page and body.first_heading is not None:
            begin = next((i for i, v in enumerate(lines) if v.strip() == body.first_heading), 0)
            search_from = begin + 1
        end = len(lines)
        if page.number == body.last_page:
            cut = _revision_index(lines, search_from)
            end = len(lines) if cut is None else cut
        result.append((page.number, "\n".join(lines[begin:end]).strip("\n")))
    return result


# --- versions ---------------------------------------------------------------------------------


def document_versions(doc: ParsedDocument) -> dict[str, str]:
    """`document_version` (`V 2.5.1`) and `product_version` (`Version 10`) from pages 1 and 2.

    A guide that only says "The version of this document is 1.3.2" gets `V 1.3.2`.
    """
    text = "\n".join(page.text for page in doc.pages[:2])
    versions: dict[str, str] = {}
    if match := _DOCUMENT_VERSION.search(text):
        versions["document_version"] = match[0]
    elif match := _SENTENCE_VERSION.search(text):
        versions["document_version"] = f"V {match[1]}"
    if match := _PRODUCT_VERSION.search(text):
        versions["product_version"] = match[0]
    return versions
