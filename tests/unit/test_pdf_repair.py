from guide_ingestor.pdf_repair import (
    Piece,
    PlacedImage,
    group_visual_lines,
    repair_markdown,
    words,
)


def piece(x0: float, baseline: float, text: str, width: float | None = None) -> Piece:
    w = width if width is not None else 5.0 * len(text)
    return Piece(x0, baseline - 9, x0 + w, baseline + 3, baseline, text)


def icon(marker: str, x0: float, baseline: float, size: float = 14) -> PlacedImage:
    return PlacedImage(marker, x0, baseline - size + 3, x0 + size, baseline + 3)


MARKDOWN = (
    "1. Open the Leave Application form from the main menu.\n\n"
    "[[IMG:5:1]]\n\n"
    "3. Press save and wait for the confirmation message."
)
PIECES = [
    piece(72, 100, "1. Open the Leave Application form from the main menu."),
    piece(72, 130, "2. Click on the", 70),
    piece(160, 130, "button to submit the form."),
    piece(72, 160, "3. Press save and wait for the confirmation message."),
]
ICON = icon("[[IMG:5:1]]", 145, 130)


def test_words_ignore_markdown_styling() -> None:
    assert words("_8._ **Click** `on` | the > Button#") == ["8", "click", "on", "the", "button"]


def test_pieces_on_one_baseline_merge_across_an_icon_only() -> None:
    lines = group_visual_lines(PIECES, [ICON])
    assert [len(line.pieces) for line in lines] == [1, 2, 1]
    far = group_visual_lines([piece(72, 100, "left", 30), piece(400, 100, "right")], [])
    assert len(far) == 2


def test_line_next_to_an_icon_is_rebuilt_after_the_preceding_line() -> None:
    fixed = repair_markdown(MARKDOWN, PIECES, [ICON])

    assert fixed.split("\n\n") == [
        "1. Open the Leave Application form from the main menu.",
        "2. Click on the [[IMG:5:1]] button to submit the form.",
        "3. Press save and wait for the confirmation message.",
    ]
    assert fixed.count("[[IMG:5:1]]") == 1


def test_line_without_a_preceding_markdown_line_goes_to_the_top() -> None:
    markdown = "[[IMG:5:1]]\n\n3. Press save and wait for the confirmation message."
    pieces = [PIECES[1], PIECES[2], PIECES[3]]

    fixed = repair_markdown(markdown, pieces, [ICON])

    assert fixed.startswith("2. Click on the [[IMG:5:1]] button to submit the form.")
    assert fixed.count("[[IMG:5:1]]") == 1


def test_line_the_converter_already_wrote_is_left_alone() -> None:
    markdown = MARKDOWN.replace(
        "[[IMG:5:1]]", "2. Click on the button to submit the form.\n\n[[IMG:5:1]]"
    )
    assert repair_markdown(markdown, PIECES, [ICON]) == markdown


def test_icon_without_a_bare_marker_is_not_moved() -> None:
    markdown = "1. Open the Leave Application form from the main menu."
    assert repair_markdown(markdown, PIECES, [ICON]) == markdown


def test_large_screenshot_beside_text_does_not_trigger_a_rebuild() -> None:
    screenshot = PlacedImage("[[IMG:5:1]]", 300, 60, 560, 400)
    assert repair_markdown(MARKDOWN, PIECES, [screenshot]) == MARKDOWN


def test_two_lines_after_the_same_anchor_keep_page_order() -> None:
    pieces = [
        piece(72, 100, "1. Open the Leave Application form from the main menu."),
        piece(72, 130, "2. Click on the", 70),
        piece(160, 130, "first button here."),
        piece(72, 160, "3. Then click on", 70),
        piece(160, 160, "second button there."),
    ]
    markdown = (
        "1. Open the Leave Application form from the main menu.\n\n[[IMG:5:1]]\n\n[[IMG:5:2]]"
    )
    fixed = repair_markdown(markdown, pieces, [ICON, icon("[[IMG:5:2]]", 145, 160)])

    assert fixed.split("\n\n")[1:] == [
        "2. Click on the [[IMG:5:1]] first button here.",
        "3. Then click on [[IMG:5:2]] second button there.",
    ]
