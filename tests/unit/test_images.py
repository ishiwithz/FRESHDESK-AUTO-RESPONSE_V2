from typing import get_args

from guide_ingestor.images import (
    ImageKind,
    ResolvedImage,
    apply_images,
    classify,
    clean_icon_label,
    icon_replacement,
    screenshot_replacement,
)
from guide_ingestor.pdf_parse import PageImage


def _img(width: int, height: int, marker: str = "[[IMG:5:1]]") -> PageImage:
    return PageImage(marker, b"png", width, height)


def test_classify() -> None:
    assert classify(_img(400, 200), 5, 1) == "screenshot"
    assert classify(_img(300, 150), 5, 1) == "screenshot"
    assert classify(_img(299, 150), 5, 1) == "icon"
    assert classify(_img(300, 149), 5, 1) == "icon"
    assert classify(_img(40, 20), 5, 1) == "icon"
    assert classify(_img(400, 200), 1, 1) == "decorative"  # page 1
    assert classify(_img(400, 200), 5, 3) == "decorative"  # hash on 3 pages
    assert classify(_img(400, 200), 5, 2) == "screenshot"
    assert classify(_img(10, 300), 5, 1) == "decorative"  # too narrow
    assert classify(_img(300, 15), 5, 1) == "decorative"  # too short
    assert classify(_img(16, 16), 5, 1) == "icon"


def _resolved(marker: str, kind: ImageKind, replacement: str) -> ResolvedImage:
    assert kind in get_args(ImageKind.__value__)
    return ResolvedImage(marker, f"hash-{marker}", kind, replacement)


def test_apply_images_replaces_markers_in_order() -> None:
    resolved = {
        "[[IMG:2:1]]": _resolved("[[IMG:2:1]]", "screenshot", "[Screenshot: the form]"),
        "[[IMG:2:2]]": _resolved("[[IMG:2:2]]", "icon", "[Edit icon]"),
        "[[IMG:2:3]]": _resolved("[[IMG:2:3]]", "screenshot", "[Screenshot: the list]"),
    }
    text = "Open [[IMG:2:2]] then\n[[IMG:2:1]]\nand finally\n[[IMG:2:3]]\n[[IMG:2:2]]"
    out, links = apply_images(text, resolved)
    assert out == (
        "Open [Edit icon] then\n[Screenshot: the form]\nand finally\n"
        "[Screenshot: the list]\n[Edit icon]"
    )
    assert links == [
        ("hash-[[IMG:2:2]]", 0),
        ("hash-[[IMG:2:1]]", 1),
        ("hash-[[IMG:2:3]]", 2),
        ("hash-[[IMG:2:2]]", 3),
    ]


def test_apply_images_removes_decorative_cleanly() -> None:
    deco = _resolved("[[IMG:3:1]]", "decorative", "")
    deco2 = _resolved("[[IMG:3:2]]", "decorative", "")
    shot = _resolved("[[IMG:3:3]]", "screenshot", "[Screenshot: x]")
    resolved = {m.marker: m for m in (deco, deco2, shot)}
    text = (
        "Click on [[IMG:3:1]] button.\n"
        "[[IMG:3:2]] Starts here\n"
        "Ends here [[IMG:3:2]]\n"
        "\n"
        "[[IMG:3:1]]\n"
        "\n"
        "[[IMG:3:1]] [[IMG:3:2]]\n"
        "Done [[IMG:3:3]]"
    )
    out, links = apply_images(text, resolved)
    assert out == "Click on button.\nStarts here\nEnds here\n\nDone [Screenshot: x]"
    assert links == [("hash-[[IMG:3:3]]", 0)]


def test_apply_images_leaves_unknown_markers() -> None:
    out, links = apply_images("see [[IMG:9:9]] here", {})
    assert out == "see [[IMG:9:9]] here"
    assert links == []


def test_clean_icon_label() -> None:
    assert clean_icon_label('"Edit".') == "Edit"
    assert clean_icon_label("  Delete icon.  ") == "Delete icon"
    assert clean_icon_label("'Save'!") == "Save"
    assert clean_icon_label("**Add**") == "Add"


def test_clean_icon_label_takes_the_first_line_and_collapses_spaces() -> None:
    assert clean_icon_label("\n  Add   new \t row.\nIt adds a row to the grid.") == "Add new row"
    assert clean_icon_label("  \n\t") == ""


def test_icon_replacement_never_doubles_icon() -> None:
    assert icon_replacement("Edit") == "[Edit icon]"
    assert icon_replacement("Edit icon") == "[Edit icon]"
    assert icon_replacement('"Edit Icon".') == "[Edit Icon]"
    assert icon_replacement("Lexicon") == "[Lexicon icon]"  # L191: a word ending in "icon"


def test_icon_replacement_bounds_the_label() -> None:
    assert icon_replacement("Add New Record Icon") == "[Add New Record Icon]"  # 4 words
    assert icon_replacement("Add a new leave row") == "[icon]"  # 5 words: generic
    long_answer = "This icon appears to be a pencil.\nIt is used to edit the record."
    assert icon_replacement(long_answer) == "[icon]"
    assert icon_replacement("Pencil\nUsed to edit the selected record in the grid.") == (
        "[Pencil icon]"
    )


def test_empty_icon_label_is_not_described() -> None:
    for answer in ("", "  \n ", '"".', "?"):
        assert icon_replacement(answer) == ""


def test_screenshot_replacement_is_one_line() -> None:
    text = " A form\n with  fields. "
    assert screenshot_replacement(text) == "[Screenshot: A form with fields.]"
    assert (
        screenshot_replacement("Line one.\n\nLine two.\r\n") == "[Screenshot: Line one. Line two.]"
    )


def test_empty_screenshot_description_is_not_described() -> None:
    assert screenshot_replacement("") == ""
    assert screenshot_replacement(" \n\t ") == ""


def test_apply_images_skips_images_without_text() -> None:
    resolved = {
        "[[IMG:4:1]]": _resolved("[[IMG:4:1]]", "icon", ""),
        "[[IMG:4:2]]": _resolved("[[IMG:4:2]]", "icon", "[Save icon]"),
    }
    out, links = apply_images("Click [[IMG:4:1]] then [[IMG:4:2]] to finish.", resolved)
    assert out == "Click then [Save icon] to finish."
    assert links == [("hash-[[IMG:4:2]]", 0)]
