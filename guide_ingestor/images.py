"""Guide images: classify, describe once, store, and swap the markers for text.

Guide screenshots go to the vision model unmasked (decision 6). Descriptions are cached in
`kb_images` by the SHA-256 of the image bytes, so a picture is described once across all guides.
The answers are bounded (prompt and output limit) and normalised when they are put into chunk
text, which also repairs a description cached before (decision 57). An empty answer is never
cached, so a later build asks again.
"""

import hashlib
import logging
import os
import re
import tempfile
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from guide_ingestor.pdf_parse import PageImage, ParsedDocument
from kb_core.ai import AIClient, AIFatalError
from kb_core.store import Conn, cached_image_description, upsert_image

type ImageKind = Literal["screenshot", "icon", "decorative"]

log = logging.getLogger(__name__)

SCREENSHOT_MIN_WIDTH = 300
SCREENSHOT_MIN_HEIGHT = 150
DECORATIVE_MAX_SIDE = 16  # under this many px wide or high (decision 44)
DECORATIVE_MIN_PAGES = 3  # the same image on this many pages of one guide (decision 44)
CONTEXT_CHARS = 600  # decision 46
# Decision 57: no personal names, ID numbers, amounts or other field values are transcribed.
SCREENSHOT_PROMPT = (
    "Describe this PeoplesHR screen for a support agent in one paragraph of at most 70 words. "
    "Name the screen, its fields and its buttons only. Do not copy personal names, ID numbers, "
    "amounts or other values shown in fields. Nearby text: {context}"
)
ICON_PROMPT = "Name this user-interface icon. Answer with only the icon's name, 1-3 words."
SCREENSHOT_MAX_TOKENS = 200  # output limit of a screenshot description (decision 57)
ICON_MAX_TOKENS = 16  # output limit of an icon label; the Responses API minimum (decision 57)
ICON_LABEL_MAX_WORDS = 4  # a longer label is shown as the generic `[icon]`
REFUSED_IMAGE_STATUS = 400  # the vision API refuses this one image (decision 58)

_MARKER = re.compile(r"([ \t]*)(\[\[IMG:\d+:\d+\]\])([ \t]*)")
_LABEL_QUOTES = " \t\r\n\"'`*‘’“”"  # noqa: RUF001
_LABEL_TAIL = _LABEL_QUOTES + ".,;:!?"


@dataclass(frozen=True)
class ResolvedImage:
    marker: str
    image_hash: str
    kind: ImageKind
    replacement: str


def image_hash(png: bytes) -> str:
    return hashlib.sha256(png).hexdigest()


def classify(image: PageImage, page_number: int, pages_with_hash: int) -> ImageKind:
    if (
        page_number == 1
        or pages_with_hash >= DECORATIVE_MIN_PAGES
        or min(image.width, image.height) < DECORATIVE_MAX_SIDE
    ):
        return "decorative"
    if image.width >= SCREENSHOT_MIN_WIDTH and image.height >= SCREENSHOT_MIN_HEIGHT:
        return "screenshot"
    return "icon"


def clean_icon_label(label: str) -> str:
    """The first line of the answer, whitespace collapsed, without quotes or end punctuation."""
    first = next((line for line in label.splitlines() if line.strip()), "")
    collapsed = " ".join(first.split())
    return collapsed.strip(_LABEL_QUOTES).rstrip(_LABEL_TAIL).strip(_LABEL_QUOTES)


def icon_replacement(label: str) -> str:
    """`[<label> icon]`; `[icon]` for a label over `ICON_LABEL_MAX_WORDS` words; `""` (the image
    counts as not described) for an empty one."""
    words = clean_icon_label(label).split()
    if not words:
        return ""
    if len(words) > ICON_LABEL_MAX_WORDS:
        return "[icon]"
    if words[-1].casefold() == "icon":
        return f"[{' '.join(words)}]"
    return f"[{' '.join(words)} icon]"


def screenshot_replacement(description: str) -> str:
    """`[Screenshot: <one paragraph>]`; `""` (not described) for an empty description."""
    paragraph = " ".join(description.split())
    return f"[Screenshot: {paragraph}]" if paragraph else ""


def _replacement(kind: ImageKind, description: str | None) -> str:
    if kind == "decorative" or description is None:
        return ""
    if kind == "icon":
        return icon_replacement(description)
    return screenshot_replacement(description)


def _relative_path(digest: str) -> str:
    """The path stored in `kb_images`: relative to IMAGES_DIR, so any machine can resolve it."""
    return f"{digest}.png"


def _save_png(images_dir: Path, digest: str, png: bytes) -> Path:
    """Write `<hash>.png` atomically unless it already exists."""
    path = images_dir / f"{digest}.png"
    if path.exists():
        return path
    images_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=images_dir, prefix=f"{digest}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(png)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return path


def _describe(ai: AIClient, image: PageImage, kind: ImageKind, context: str) -> str:
    if kind == "icon":
        return ai.describe_image(image.png, ICON_PROMPT, max_output_tokens=ICON_MAX_TOKENS)
    return ai.describe_image(
        image.png,
        SCREENSHOT_PROMPT.format(context=context[:CONTEXT_CHARS]),
        max_output_tokens=SCREENSHOT_MAX_TOKENS,
    )


def resolve_images(
    conn: Conn,
    ai: AIClient,
    doc: ParsedDocument,
    contexts: Mapping[str, str],
    images_dir: Path,
    vision_model: str,
    *,
    source_id: str = "",
) -> dict[str, ResolvedImage]:
    """Classify every marker, describe each distinct image once, store files and `kb_images` rows.

    Returns the resolution per marker. Decorative images get a row without description and no AI
    call; when a hash is decorative on one page and real on another, the real kind and its
    description win. Rows exist before the caller publishes the version that links to them. An
    image without a description (an empty answer, or one the vision API refuses) gets no text
    and no row and is logged as a warning; `source_id` names the guide in the log.
    """
    entries = [(page.number, image) for page in doc.pages for image in page.images]
    hashes = {image.marker: image_hash(image.png) for _, image in entries}
    pages_per_hash: defaultdict[str, set[int]] = defaultdict(set)
    for number, image in entries:
        pages_per_hash[hashes[image.marker]].add(number)

    kinds: dict[str, ImageKind] = {}
    members: defaultdict[str, list[PageImage]] = defaultdict(list)
    for number, image in entries:
        digest = hashes[image.marker]
        kinds[image.marker] = classify(image, number, len(pages_per_hash[digest]))
        members[digest].append(image)

    descriptions = {
        digest: _resolve_hash(
            conn, ai, images, kinds, contexts, images_dir, vision_model, source_id
        )
        for digest, images in members.items()
    }
    return {
        marker: ResolvedImage(
            marker, hashes[marker], kind, _replacement(kind, descriptions[hashes[marker]])
        )
        for marker, kind in kinds.items()
    }


def _resolve_hash(
    conn: Conn,
    ai: AIClient,
    images: list[PageImage],
    kinds: Mapping[str, ImageKind],
    contexts: Mapping[str, str],
    images_dir: Path,
    vision_model: str,
    source_id: str,
) -> str | None:
    """Describe one distinct image (unless cached) and store it; None when it is decorative, the
    answer is empty or the vision API refuses the image with a 400 (decision 58). Then nothing
    is stored, so a later build asks again; any other AI error fails the guide."""
    first = images[0]
    digest = image_hash(first.png)
    real = next((i for i in images if kinds[i.marker] != "decorative"), None)
    if real is None:
        _save_png(images_dir, digest, first.png)
        upsert_image(conn, digest, "decorative", None, _relative_path(digest), None)
        return None
    cached = cached_image_description(conn, digest)
    if cached is not None and cached.strip():
        _save_png(images_dir, digest, real.png)
        return cached
    kind = kinds[real.marker]
    try:
        description = _describe(ai, real, kind, contexts.get(real.marker, ""))
    except AIFatalError as exc:
        if exc.status_code != REFUSED_IMAGE_STATUS:  # authentication, model: the guide fails
            raise
        _log_undescribed(source_id, digest, kind, str(exc))
        return None
    if not description.strip():
        _log_undescribed(source_id, digest, kind, "empty answer")
        return None
    _save_png(images_dir, digest, real.png)
    upsert_image(conn, digest, kind, description, _relative_path(digest), vision_model)
    return description


def _log_undescribed(source_id: str, digest: str, kind: ImageKind, detail: str) -> None:
    log.warning(
        "image not described",
        extra={"file": source_id, "image_hash": digest, "kind": kind, "detail": detail},
    )


def apply_images(
    text: str, resolved: Mapping[str, ResolvedImage]
) -> tuple[str, list[tuple[str, int]]]:
    """Swap image markers for their text; returns the text and (image_hash, position) links.

    Positions count the kept (non-decorative) images in text order. Decorative markers vanish
    without leaving doubled spaces or empty lines; unknown markers are left as they are.
    """
    links: list[tuple[str, int]] = []
    out: list[str] = []
    skip_blank = False

    def swap(match: re.Match[str]) -> str:
        before, marker, after = match.groups()
        image = resolved.get(marker)
        if image is None:
            return match.group(0)
        if image.kind == "decorative" or not image.replacement:
            return " " if before and after else ""
        links.append((image.image_hash, len(links)))
        return before + image.replacement + after

    for line in text.split("\n"):
        new = _MARKER.sub(swap, line) if "[[IMG:" in line else line
        if new != line and not new.strip():
            skip_blank = bool(out) and not out[-1].strip()
            continue
        if skip_blank and not line.strip():
            skip_blank = False
            continue
        skip_blank = False
        out.append(new)
    return "\n".join(out), links
