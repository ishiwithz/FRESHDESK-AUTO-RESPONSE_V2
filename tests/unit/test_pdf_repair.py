from guide_ingestor.pdf_repair import (
    Piece,
    PlacedImage,
    group_visual_lines,
    repair_markdown,
    words,
)


def piece(x0: float, baseline: float, text: str, width: float | None = None) -> Piece:
    """A text line whose characters are spread evenly over `width` (default 5 pt each)."""
    w = width if width is not None else 5.0 * len(text)
    step = w / len(text)
    centres = tuple(x0 + step * (n + 0.5) for n in range(len(text)))
    return Piece(x0, baseline - 9, x0 + w, baseline + 3, baseline, text, centres)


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


def _table_blocks(markdown: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    previous = False
    for line in markdown.split("\n"):
        if line.startswith("|"):
            if not previous:
                blocks.append([])
            blocks[-1].append(line)
        previous = line.startswith("|")
    return blocks


TABLE_MARKDOWN = (
    "The validations below apply to every record.\n\n"
    "|Field|Check the end time|\n"
    "|---|---|\n"
    "|First row cell|Check the end time|\n"
    "|Second row cell|Check the end time|\n\n"
    "[[IMG:7:1]]\n\n"
    "open the next window."
)
TABLE_PIECES = [
    piece(72, 100, "The validations below apply to every record."),
    piece(72, 130, "Field"),
    piece(300, 130, "Check the end time"),
    piece(72, 160, "First row cell"),
    piece(300, 160, "Check the end time"),
    piece(72, 190, "Second row cell"),
    piece(300, 190, "Check the end time"),
    piece(72, 230, "To add a break click on the", 130),
    piece(230, 230, "button, which will"),
    piece(72, 250, "open the next window."),
]


def test_rebuilt_line_goes_after_a_table_whose_header_repeats_the_anchor() -> None:
    fixed = repair_markdown(TABLE_MARKDOWN, TABLE_PIECES, [icon("[[IMG:7:1]]", 208, 230)])

    (table,) = _table_blocks(fixed)
    assert table == TABLE_MARKDOWN.split("\n")[2:6]  # header, |---|, both rows, unbroken
    assert fixed.split("\n\n")[-3:] == [
        "\n".join(table),
        "To add a break click on the [[IMG:7:1]] button, which will",
        "open the next window.",
    ]
    assert fixed.count("[[IMG:7:1]]") == 1


def test_rebuilt_line_goes_directly_before_its_continuation() -> None:
    # A screenshot sits between the table and the icon line, so "after the table" is too early.
    markdown = TABLE_MARKDOWN.replace("[[IMG:7:1]]", "[[IMG:7:1]]\n\n[[IMG:7:2]]")
    pieces = [*TABLE_PIECES[:7], piece(72, 430, "To add a break click on the", 130)]
    pieces += [piece(230, 430, "button, which will"), piece(72, 450, "open the next window.")]
    screenshot = PlacedImage("[[IMG:7:2]]", 72, 210, 400, 400)

    fixed = repair_markdown(markdown, pieces, [icon("[[IMG:7:1]]", 208, 430), screenshot])

    assert fixed.split("\n\n")[-4:] == [
        "\n".join(TABLE_MARKDOWN.split("\n")[2:6]),
        "[[IMG:7:2]]",
        "To add a break click on the [[IMG:7:1]] button, which will",
        "open the next window.",
    ]


def test_repeated_preceding_line_uses_the_copy_that_fits_reading_order() -> None:
    markdown = (
        "Fill in the employee details.\n\nPress next to continue.\n\n"
        "Fill in the employee details.\n\n[[IMG:5:1]]\n\nClose the form when finished."
    )
    pieces = [
        piece(72, 100, "Fill in the employee details."),
        piece(72, 130, "Press next to continue."),
        piece(72, 160, "Fill in the employee details."),
        piece(72, 190, "2. Click on the", 70),
        piece(160, 190, "button to save."),
        piece(72, 250, "Close the form when finished."),
    ]

    fixed = repair_markdown(markdown, pieces, [icon("[[IMG:5:1]]", 145, 190)])

    assert fixed.split("\n\n") == [
        "Fill in the employee details.",
        "Press next to continue.",
        "Fill in the employee details.",
        "2. Click on the [[IMG:5:1]] button to save.",
        "Close the form when finished.",
    ]


def test_marker_goes_between_the_words_around_the_icon() -> None:
    # One PDF line "Click on" + spaces + "Button", the icon drawn over the spaces.
    markdown = "Search for an employee record.\n\n[[IMG:9:1]]"
    pieces = [
        piece(72, 100, "Search for an employee record."),
        piece(316, 130, "Click on         Button", 46.6),
    ]
    spaces_icon = PlacedImage("[[IMG:9:1]]", 336.6, 121, 346.3, 131)

    fixed = repair_markdown(markdown, pieces, [spaces_icon])

    assert fixed.split("\n\n") == ["Search for an employee record.", "Click on [[IMG:9:1]] Button"]


def test_icon_partly_over_a_label_keeps_the_label_whole() -> None:
    markdown = "Intro line of the diagram page.\n\n[[IMG:9:1]]"
    pieces = [piece(72, 100, "Intro line of the diagram page."), piece(300, 150, "Sub Unit A", 60)]
    overlapping = PlacedImage("[[IMG:9:1]]", 340, 135, 370, 165)

    fixed = repair_markdown(markdown, pieces, [overlapping])

    assert fixed.split("\n\n")[-1] == "Sub Unit A [[IMG:9:1]]"


def test_second_line_beside_a_tall_icon_is_rebuilt_as_text_only() -> None:
    pieces = [*PIECES[:3], piece(72, 145, "This keeps the changes you made today."), PIECES[3]]
    tall = PlacedImage("[[IMG:5:1]]", 145, 119, 167, 141)  # 22 pt: touches both lines

    fixed = repair_markdown(MARKDOWN, pieces, [tall])

    assert fixed.split("\n\n") == [
        "1. Open the Leave Application form from the main menu.",
        "2. Click on the [[IMG:5:1]] button to submit the form.",
        "This keeps the changes you made today.",
        "3. Press save and wait for the confirmation message.",
    ]


def test_one_word_line_anchors_the_rebuilt_line() -> None:
    markdown = (
        "The colour of each box will be varied as\n\nfollows.\n\n"
        "The colour shows the status of the record.\n\n[[IMG:5:1]]"
    )
    pieces = [
        piece(72, 100, "The colour of each box will be varied as"),
        piece(72, 120, "follows."),
        piece(72, 160, "2. Click on the", 70),
        piece(160, 160, "button to save."),
        piece(72, 220, "The colour shows the status of the record."),
    ]

    fixed = repair_markdown(markdown, pieces, [icon("[[IMG:5:1]]", 145, 160)])

    assert fixed.split("\n\n") == [
        "The colour of each box will be varied as",
        "follows.",
        "2. Click on the [[IMG:5:1]] button to save.",
        "The colour shows the status of the record.",
    ]
