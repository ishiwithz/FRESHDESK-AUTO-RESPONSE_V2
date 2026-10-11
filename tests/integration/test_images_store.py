import hashlib
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest

from guide_ingestor.images import (
    ICON_PROMPT,
    SCREENSHOT_PROMPT,
    apply_images,
    image_hash,
    resolve_images,
)
from guide_ingestor.pdf_parse import PageImage, ParsedDocument, ParsedPage
from kb_core.store import (
    NewChunk,
    NewDocument,
    cached_image_description,
    publish_version,
    upsert_image,
)
from tests.support.fake_ai import FakeAI

MODEL = "text-embedding-3-large@1024"
type Conn = psycopg.Connection[dict[str, Any]]


def _png(label: str) -> bytes:
    # Unique per call so a hash left in the database by another test never looks cached.
    return f"png-{label}-{uuid.uuid4().hex}".encode()


def _page(number: int, *images: PageImage) -> ParsedPage:
    markdown = "\n".join(i.marker for i in images)
    return ParsedPage(number, markdown, markdown, tuple(images))


def _doc_of(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(pages=tuple(pages))


def _shot(page: int, n: int, png: bytes) -> PageImage:
    return PageImage(f"[[IMG:{page}:{n}]]", png, 400, 200)


def _icon(page: int, n: int, png: bytes) -> PageImage:
    return PageImage(f"[[IMG:{page}:{n}]]", png, 40, 20)


def test_resolve_describes_once_and_caches(db: Conn, tmp_path: Path) -> None:
    shot_png = _png("shot")
    icon_png = _png("icon")
    deco_png = _png("deco")
    doc = _doc_of(
        _page(1, _shot(1, 1, deco_png)),
        _page(2, _shot(2, 1, shot_png), _icon(2, 2, icon_png)),
        _page(3, _shot(3, 1, shot_png)),
    )
    contexts = {"[[IMG:2:1]]": "x" * 700, "[[IMG:3:1]]": "other", "[[IMG:2:2]]": "near icon"}
    images_dir = tmp_path / "images"
    ai = FakeAI()

    resolved = resolve_images(db, ai, doc, contexts, images_dir, "gpt-vision")

    # one call for the screenshot (shared by two pages), one for the icon, none for decorative
    assert len(ai.describe_inputs) == 2
    sent = dict(ai.describe_inputs)
    assert sent[shot_png] == SCREENSHOT_PROMPT.format(context="x" * 600)
    assert sent[icon_png] == ICON_PROMPT
    shot_hash = image_hash(shot_png)
    assert shot_hash == hashlib.sha256(shot_png).hexdigest()
    first = resolved["[[IMG:2:1]]"]
    assert (first.kind, first.image_hash) == ("screenshot", shot_hash)
    assert first.replacement == f"[Screenshot: fake description {shot_hash[:8]}]"
    assert resolved["[[IMG:3:1]]"].replacement == first.replacement
    assert resolved["[[IMG:2:2]]"].kind == "icon"
    assert resolved["[[IMG:2:2]]"].replacement.endswith(" icon]")
    assert resolved["[[IMG:1:1]]"].kind == "decorative"
    assert resolved["[[IMG:1:1]]"].replacement == ""

    # files written once, rows stored
    names = sorted(p.name for p in images_dir.iterdir())
    assert names == sorted(f"{image_hash(p)}.png" for p in (shot_png, icon_png, deco_png))
    assert (images_dir / f"{shot_hash}.png").read_bytes() == shot_png
    assert cached_image_description(db, shot_hash) == f"fake description {shot_hash[:8]}"
    assert cached_image_description(db, image_hash(deco_png)) is None
    row = db.execute(
        "SELECT kind, model FROM kb_images WHERE image_hash = %s", (image_hash(deco_png),)
    ).fetchone()
    assert row == {"kind": "decorative", "model": None}
    paths = db.execute(
        "SELECT image_hash, file_path FROM kb_images WHERE image_hash = ANY(%s)",
        ([image_hash(p) for p in (shot_png, icon_png, deco_png)],),
    ).fetchall()
    assert len(paths) == 3
    for r in paths:
        assert r["file_path"] == f"{r['image_hash']}.png"
        assert (images_dir / r["file_path"]).is_file()

    # a second guide with the same screenshot: no AI call, file untouched
    mtime = (images_dir / f"{shot_hash}.png").stat().st_mtime_ns
    ai2 = FakeAI()
    doc2 = _doc_of(_page(4, _shot(4, 1, shot_png)))
    again = resolve_images(db, ai2, doc2, {"[[IMG:4:1]]": "ctx"}, images_dir, "gpt-vision")
    assert ai2.describe_inputs == []
    assert again["[[IMG:4:1]]"].replacement == first.replacement
    assert (images_dir / f"{shot_hash}.png").stat().st_mtime_ns == mtime


def test_resolve_never_overwrites_existing_file(db: Conn, tmp_path: Path) -> None:
    png = _png("keep")
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    (images_dir / f"{image_hash(png)}.png").write_bytes(b"existing")
    resolve_images(db, FakeAI(), _doc_of(_page(2, _shot(2, 1, png))), {}, images_dir, "m")
    assert (images_dir / f"{image_hash(png)}.png").read_bytes() == b"existing"
    assert [p.name for p in images_dir.iterdir()] == [f"{image_hash(png)}.png"]


def test_resolve_describes_hash_first_seen_as_decorative(db: Conn, tmp_path: Path) -> None:
    png = _png("late")
    ai = FakeAI()
    # first guide: only on page 1, so decorative and stored without a description
    resolve_images(db, ai, _doc_of(_page(1, _shot(1, 1, png))), {}, tmp_path, "m")
    assert ai.describe_inputs == []
    # second guide: the same image is a real screenshot on page 3
    resolved = resolve_images(db, ai, _doc_of(_page(3, _shot(3, 1, png))), {}, tmp_path, "m")
    assert len(ai.describe_inputs) == 1
    assert resolved["[[IMG:3:1]]"].kind == "screenshot"
    assert cached_image_description(db, image_hash(png)) is not None


def test_blank_cached_description_is_asked_again(db: Conn, tmp_path: Path) -> None:
    png = _png("blank")
    upsert_image(db, image_hash(png), "screenshot", "  ", f"{image_hash(png)}.png", "old")
    ai = FakeAI()
    resolved = resolve_images(db, ai, _doc_of(_page(2, _shot(2, 1, png))), {}, tmp_path, "m")
    assert len(ai.describe_inputs) == 1
    description = f"fake description {image_hash(png)[:8]}"
    assert resolved["[[IMG:2:1]]"].replacement == f"[Screenshot: {description}]"
    assert cached_image_description(db, image_hash(png)) == description  # the blank is filled


def test_resolve_then_apply_round_trip(db: Conn, tmp_path: Path) -> None:
    png = _png("rt")
    doc = _doc_of(_page(2, _shot(2, 1, png)))
    resolved = resolve_images(db, FakeAI(), doc, {}, tmp_path, "m")
    text, links = apply_images("Step [[IMG:2:1]] done", resolved)
    assert text.startswith("Step [Screenshot: fake description ")
    assert links == [(image_hash(png), 0)]


def _doc(sid: str) -> NewDocument:
    return NewDocument("guide", sid, "Title", "h1", module_code="ABS")


def _chunks(n: int = 2) -> list[NewChunk]:
    texts = [f"text {i}" for i in range(n)]
    vectors = FakeAI().embed_texts(texts)
    return [
        NewChunk(i, "section", t, t, v) for i, (t, v) in enumerate(zip(texts, vectors, strict=True))
    ]


def _count(db: Conn, table: str) -> int:
    row = db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()
    assert row is not None
    return int(row["n"])


def test_publish_with_images_and_links_is_atomic(db: Conn, tmp_path: Path) -> None:
    sid = f"t7-{uuid.uuid4().hex[:10]}"
    h = image_hash(_png("pub"))
    upsert_image(db, h, "screenshot", "a screen", str(tmp_path / f"{h}.png"), "m")
    upsert_image(db, h, "screenshot", "other text", "elsewhere.png", "m2")  # insert if missing
    assert cached_image_description(db, h) == "a screen"

    doc_id = publish_version(
        db,
        _doc(sid),
        _chunks(),
        MODEL,
        chunk_images={0: [(h, 0), (h, 1)], 1: [(h, 0)]},
        links=[("HRM-HBS-ABS-UGD", "see Absence"), ("HRM-HBS-ABS-UGD", "again"), ("HRM-X", None)],
    )

    rows = db.execute(
        "SELECT c.chunk_index, ci.image_hash, ci.position FROM kb_chunk_images ci "
        "JOIN kb_chunks c ON c.id = ci.chunk_id WHERE c.document_id = %s "
        "ORDER BY c.chunk_index, ci.position",
        (doc_id,),
    ).fetchall()
    assert [(r["chunk_index"], r["image_hash"], r["position"]) for r in rows] == [
        (0, h, 0),
        (0, h, 1),
        (1, h, 0),
    ]
    links = db.execute(
        "SELECT target_code, link_text FROM kb_document_links WHERE from_document = %s "
        "ORDER BY target_code",
        (doc_id,),
    ).fetchall()
    assert [(r["target_code"], r["link_text"]) for r in links] == [
        ("HRM-HBS-ABS-UGD", "see Absence"),
        ("HRM-X", None),
    ]

    # an unknown image hash fails the whole publish and rolls everything back
    before = {
        t: _count(db, t)
        for t in ("kb_documents", "kb_chunks", "kb_chunk_images", "kb_document_links")
    }
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        publish_version(
            db,
            _doc(sid),
            _chunks(),
            MODEL,
            chunk_images={0: [(h, 0)], 1: [("unknown-hash", 0)]},
            links=[("HRM-NEW", None)],
        )
    after = {t: _count(db, t) for t in before}
    assert after == before
