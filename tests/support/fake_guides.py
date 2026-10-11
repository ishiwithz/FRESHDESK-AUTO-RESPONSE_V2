"""Synthetic guides for pipeline and scan tests (no PDFs, no real guide text).

A test "PDF" is a small UTF-8 file holding the markdown of the guide's one body page. `FakeParser`
turns it into a four-page `ParsedDocument` shaped like a real guide: a cover with the versions, a
printed contents page built from the body's numbered headings, the body page with the running
header and footer, and a final "Change Control" page with a staff name that must never reach a
chunk. Every `[[IMG:3:n]]` marker in the body becomes a page image.
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from guide_ingestor.pdf_parse import PageImage, ParsedDocument, ParsedPage, PdfParseError

RULE = "_" * 40
CODE = "HRM-HBS-TST-UGD"
STAFF_NAME = "Quintessa Staffordshire"
BROKEN = b"BROKEN"
SCREENSHOT = (400, 200)

_MARKER = re.compile(r"\[\[IMG:3:(\d+)\]\]")
_NUMBERED = re.compile(r"^(?P<number>\d+(?:\.\d+)*)\s+(?P<title>\S.*)$")


def sentences(topic: str, count: int) -> str:
    """`count` plain sentences about `topic` (about 14 tokens each)."""
    return " ".join(
        f"The {topic} screen explains rule number {i} so that the user can follow it."
        for i in range(1, count + 1)
    )


def standard_body(topic: str) -> str:
    """Two numbered sections; 1.1 has a screenshot and a reference to another guide."""
    return (
        "## **1 Overview**\n\n"
        f"{sentences(topic, 4)}\n\n"
        f"### 1.1 Applying for {topic}\n\n"
        f"1. Open the {topic} screen from the main menu and check the details shown.\n"
        "[[IMG:3:1]]\n"
        f"2. Click Save to keep the {topic} request and wait for the confirmation.\n\n"
        f"Refer to the Document HBS-HRM-SOL (Eligibility Configurator) for the {topic} rules.\n"
    )


def write_guide(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body.encode("utf-8"))
    return path


def _toc_text(body: str) -> str:
    lines = ["Table of Contents"]
    for line in body.split("\n"):
        if not line.startswith("#"):
            continue
        match = _NUMBERED.match(line.lstrip("# ").replace("**", "").strip())
        if match:
            lines += [match["number"], f"{match['title']} ......... 3"]
    return "\n".join(lines) + "\n"


class FakeParser:
    """`PdfParser` for the test files above; bytes starting with `BROKEN` fail like a bad PDF."""

    def __init__(
        self, sizes: Mapping[int, tuple[int, int]] | None = None, unplaced_images: int = 0
    ) -> None:
        self.sizes = dict(sizes or {})
        self.unplaced_images = unplaced_images
        self.salt = uuid.uuid4().hex  # image bytes differ per parser: no description is cached
        self.parsed: list[str] = []

    def png(self, name: str, n: int) -> bytes:
        return f"png-{self.salt}-{name}-{n}".encode()

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        self.parsed.append(name)
        if data.startswith(BROKEN):
            raise PdfParseError(f"{name}: not a readable PDF")
        body = data.decode("utf-8")
        images = tuple(
            PageImage(f"[[IMG:3:{n}]]", self.png(name, n), *self.sizes.get(n, SCREENSHOT))
            for n in sorted({int(m) for m in _MARKER.findall(body)})
        )
        header = f"{RULE}\n{CODE}\n\n"
        footer = f"\n\n{RULE}\n{CODE}    External | Confidential    Page 3 of 4\n"
        change_control = (
            f"{header}## Change Control\n\n|Version|Date|Description|Author|\n|---|---|---|---|\n"
            f"|1.0|01/02/2020|First release|{STAFF_NAME}|\n"
        )
        pages = (
            ParsedPage(1, "**User Guide**", "PeoplesHR\nUser Guide\nV 2.5.1\nVersion 10\n", ()),
            ParsedPage(2, f"{header}# **Table of Contents**\n", _toc_text(body), ()),
            ParsedPage(3, header + body + footer, f"{CODE}\n{body}", images),
            ParsedPage(4, change_control, f"{CODE}\nChange Control\n{STAFF_NAME}\n", ()),
        )
        return ParsedDocument(pages=pages, unplaced_images=self.unplaced_images)


class NoRevisionParser(FakeParser):
    """A guide without a revision history: the Change Control page is missing."""

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        parsed = super().parse(data, name)
        return replace(parsed, pages=parsed.pages[:3])


class StaleContentsParser(FakeParser):
    """A contents list whose first entry has no heading in the body (an outdated list)."""

    def parse(self, data: bytes, name: str) -> ParsedDocument:
        parsed = super().parse(data, name)
        contents = parsed.pages[1]
        text = contents.text.replace(
            "Table of Contents\n", "Table of Contents\n0\nRelease Notes ......... 3\n", 1
        )
        return replace(
            parsed, pages=(parsed.pages[0], replace(contents, text=text), *parsed.pages[2:])
        )
