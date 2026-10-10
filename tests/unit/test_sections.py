import re
from itertools import pairwise

import pytest

from guide_ingestor.outline import TocEntry
from guide_ingestor.sections import (
    Piece,
    Section,
    _step_blocks,
    build_sections,
    count_tokens,
    find_document_links,
    inline_note_tables,
    split_section,
)

MODULE = "Absence Management"
PREFIX = "PeoplesHR > Absence Management > "
NUMBERED_TOC = [
    TocEntry("2", "Setup", 1),
    TocEntry("2.1", "Leave Types", 2),
    TocEntry("2.1.1", "Eligibility", 3),
    TocEntry("2.2", "Approvals", 2),
]


def _prose(label: str, sentences: int = 6) -> str:
    """Filler of roughly 12 tokens per sentence; each sentence is unique."""
    return " ".join(
        f"Sentence {label} {i} explains how the leave balance is worked out."
        for i in range(sentences)
    )


def _build(markdown: str, toc: list[TocEntry]) -> list[Section]:
    return build_sections([(5, markdown)], toc, MODULE)


def test_count_tokens_is_cl100k() -> None:
    assert count_tokens("") == 0
    assert count_tokens("hello world") == 2
    assert count_tokens("<|endoftext|>") > 1  # special-token text is plain text here


def test_sections_follow_toc_numbers() -> None:
    markdown = "\n\n".join(
        [
            "# **2 Setup**",
            _prose("setup"),
            "## **2.1 Leave Types**",
            _prose("types"),
            "1. Click Save",
            "**Remember this**",
            "# **2.1.1 Eligibility**",
            _prose("elig"),
        ]
    )
    sections = _build(markdown, NUMBERED_TOC)
    assert [(s.number, s.title, s.level) for s in sections] == [
        ("2", "Setup", 1),
        ("2.1", "Leave Types", 2),
        ("2.1.1", "Eligibility", 3),
    ]
    assert sections[2].heading_path == (PREFIX + "2 Setup > 2.1 Leave Types > 2.1.1 Eligibility")
    assert "1. Click Save" in sections[1].body
    assert "**Remember this**" in sections[1].body


def test_sibling_resets_the_path() -> None:
    markdown = "\n\n".join(
        ["## **2.1 Leave Types**", _prose("a"), "## **2.2 Approvals**", _prose("b")]
    )
    sections = _build(markdown, NUMBERED_TOC)
    assert [s.heading_path for s in sections] == [
        PREFIX + "2.1 Leave Types",
        PREFIX + "2.2 Approvals",
    ]


def test_heading_only_section_dropped_but_in_path() -> None:
    markdown = "\n\n".join(
        ["# **2 Setup**", "[[IMG:5:1]]", "## **2.1 Leave Types**", _prose("types")]
    )
    sections = _build(markdown, NUMBERED_TOC)
    assert [s.number for s in sections] == ["2.1"]
    assert sections[0].heading_path == PREFIX + "2 Setup > 2.1 Leave Types"


def test_heading_not_in_toc_is_text() -> None:
    markdown = "\n\n".join(["# **2 Setup**", _prose("setup"), "# **9.9 Not in TOC**", _prose("x")])
    sections = _build(markdown, NUMBERED_TOC)
    assert len(sections) == 1
    assert "# **9.9 Not in TOC**" in sections[0].body


def test_no_toc_uses_markdown_headings() -> None:
    markdown = "\n\n".join(
        ["# Getting Started", _prose("a"), "## Install", _prose("b"), "**Bold line**", _prose("c")]
    )
    sections = _build(markdown, [])
    assert [(s.number, s.title, s.level) for s in sections] == [
        (None, "Getting Started", 1),
        (None, "Install", 2),
    ]
    assert sections[1].heading_path == PREFIX + "Getting Started > Install"
    assert "**Bold line**" in sections[1].body


def test_unnumbered_toc_headings_by_title() -> None:
    toc = [
        TocEntry(None, "Overview", 1),
        TocEntry(None, "Web Payroll Life Cycle", 1),
        TocEntry(None, "Administrative Section Flowchart", 1),
    ]
    markdown = "\n\n".join(
        [
            "## **Overview**",
            _prose("o"),
            "### **Web Payroll Life Cycle**",
            _prose("w"),
            "**Administrative Section Flowchart**",
            _prose("f"),
            "## **Something else**",
            _prose("s"),
        ]
    )
    sections = _build(markdown, toc)
    assert [(s.title, s.level) for s in sections] == [
        ("Overview", 1),
        ("Web Payroll Life Cycle", 2),
        ("Administrative Section Flowchart", 2),
    ]
    assert sections[2].heading_path == PREFIX + "Overview > Administrative Section Flowchart"
    assert "## **Something else**" in sections[2].body


def test_bold_only_numbered_heading() -> None:
    toc = [TocEntry("2", "Setup", 1), TocEntry("2.3.1", "Users Functions", 3)]
    markdown = "\n\n".join(
        ["## **2 Setup**", _prose("a"), "**2.3.1** **Users Functions**", _prose("b")]
    )
    sections = _build(markdown, toc)
    assert [(s.number, s.title, s.level) for s in sections] == [
        ("2", "Setup", 1),
        ("2.3.1", "Users Functions", 3),
    ]


def test_outdated_toc_number_matched_by_title() -> None:
    toc = [TocEntry("2", "Setup", 1), TocEntry("2.2", "Navigation", 2)]
    markdown = "\n\n".join(["## **2 Setup**", _prose("a"), "**2.1.1** **Navigation**", _prose("b")])
    sections = _build(markdown, toc)
    assert [(s.number, s.title, s.level) for s in sections] == [
        ("2", "Setup", 1),
        ("2.1.1", "Navigation", 3),
    ]
    assert sections[1].heading_path == PREFIX + "2 Setup > 2.1.1 Navigation"


def test_level_four_heading_under_confirmed_parent() -> None:
    toc = [TocEntry("2", "Setup", 1), TocEntry("2.1", "Leave Types", 2)]
    markdown = "\n\n".join(
        [
            "## **2 Setup**",
            _prose("a"),
            "### **2.1 Leave Types**",
            _prose("b"),
            "**2.1.1** **Eligibility**",
            _prose("c"),
            "#### **2.1.1.1 Part Time**",
            _prose("d"),
        ]
    )
    sections = _build(markdown, toc)
    assert [(s.number, s.title, s.level) for s in sections] == [
        ("2", "Setup", 1),
        ("2.1", "Leave Types", 2),
        ("2.1.1", "Eligibility", 3),
        ("2.1.1.1", "Part Time", 4),
    ]
    assert sections[3].heading_path == (
        PREFIX + "2 Setup > 2.1 Leave Types > 2.1.1 Eligibility > 2.1.1.1 Part Time"
    )


def test_bold_numbered_line_without_confirmed_parent_is_text() -> None:
    toc = [TocEntry("2", "Setup", 1), TocEntry("2.1", "Leave Types", 2)]
    markdown = "\n\n".join(
        [
            "## **2 Setup**",
            _prose("a"),
            "**3.4.1** **Eligibility**",  # parent 3.4 never confirmed
            "**2.1.1** **Eligibility**",  # parent 2.1 not yet seen: the TOC entry comes later
            "1.2 Not shaped like a heading",
            _prose("b"),
            "2.5.1 Plain text that is not a heading either",
        ]
    )
    sections = _build(markdown, toc)
    assert [s.number for s in sections] == ["2"]
    assert "**3.4.1** **Eligibility**" in sections[0].body
    assert "**2.1.1** **Eligibility**" in sections[0].body


def test_repeated_heading_is_body_text() -> None:
    markdown = "\n\n".join(
        [
            "## **2 Setup**",
            _prose("a"),
            "### **2.1 Leave Types**",
            _prose("b"),
            "## **2 Setup**",
            _prose("c"),
        ]
    )
    sections = _build(markdown, NUMBERED_TOC)
    assert [s.number for s in sections] == ["2", "2.1"]
    assert "## **2 Setup**" in sections[1].body


def test_list_step_with_toc_number_is_not_heading() -> None:
    toc = [TocEntry("1", "Introduction", 1), TocEntry("2", "Setup", 1)]
    markdown = "\n\n".join(
        ["## **2 Setup**", "1. The Configure Leave Rules screen opens.", _prose("a")]
    )
    sections = _build(markdown, toc)
    assert [s.number for s in sections] == ["2"]
    assert "1. The Configure Leave Rules screen opens." in sections[0].body


def test_table_row_is_never_heading() -> None:
    markdown = "\n".join(["## **2 Setup**", _prose("a"), "|2.1 Leave Types|x|", _prose("b")])
    sections = _build(markdown, NUMBERED_TOC)
    assert [s.number for s in sections] == ["2"]
    assert "|2.1 Leave Types|x|" in sections[0].body


def test_text_before_first_heading() -> None:
    short = _build("A short lead-in.\n\n## **2 Setup**\n\n" + _prose("a"), NUMBERED_TOC)
    assert [s.number for s in short] == ["2"]

    long = _build(_prose("lead", 8) + "\n\n## **2 Setup**\n\n" + _prose("a"), NUMBERED_TOC)
    assert [(s.title, s.level, s.number) for s in long] == [
        ("Overview", 1, None),
        ("Setup", 1, "2"),
    ]
    assert long[0].heading_path == PREFIX + "Overview"
    assert long[1].heading_path == PREFIX + "2 Setup"


def test_page_range_and_image_markers() -> None:
    pages = [
        (7, "## **2 Setup**\n\n" + _prose("a")),
        (8, "[[IMG:8:1]]\n\n" + _prose("b") + "\n\n## **2.1 Leave Types**\n\n" + _prose("c")),
        (9, _prose("d")),
    ]
    sections = build_sections(pages, NUMBERED_TOC, MODULE)
    assert [(s.number, s.page_from, s.page_to) for s in sections] == [
        ("2", 7, 8),
        ("2.1", 8, 9),
    ]
    assert "[[IMG:8:1]]" in sections[0].body


def test_no_sections_when_nothing_to_keep() -> None:
    assert build_sections([], NUMBERED_TOC, MODULE) == []


# --- splitting --------------------------------------------------------------------------------


def _section(body: str, path: str = PREFIX + "3 Big Section") -> Section:
    return Section("3", "Big Section", 1, path, body, 10, 12)


def _embed(piece: Piece) -> str:
    return piece.section.heading_path + "\n" + piece.text


def test_split_keeps_a_section_that_fits_whole() -> None:
    section = _section(_prose("a"))
    pieces = split_section(section, 800)
    assert [(p.text, p.part) for p in pieces] == [(section.body, 1)]
    assert pieces[0].section is section


def test_split_at_numbered_steps_never_inside_a_step() -> None:
    steps = [f"{n}. {_prose(f'step{n}', 8)}" for n in range(1, 21)]
    section = _section("Intro line.\n\n" + "\n\n".join(steps))
    assert count_tokens(section.body) > 1800
    pieces = split_section(section, 800)
    assert len(pieces) >= 3
    assert [p.part for p in pieces] == list(range(1, len(pieces) + 1))
    for piece in pieces:
        assert count_tokens(_embed(piece)) <= 800
        assert _embed(piece).startswith(section.heading_path + "\n")
    for step in steps:
        assert sum(step in piece.text for piece in pieces) == 1


def test_split_packs_consecutive_steps_up_to_the_limit() -> None:
    steps = [f"{n}. {_prose(f'step{n}', 4)}" for n in range(1, 41)]
    pieces = split_section(_section("\n\n".join(steps)), 800)
    # Greedy packing: no piece could have taken the first step of the next one.
    for left, right in pairwise(pieces):
        first_step = right.text.split("\n\n")[0]
        assert count_tokens(_embed(left) + "\n\n" + first_step) > 800


def test_split_roman_numeral_steps_and_marker_stays_with_its_step() -> None:
    steps = [
        f"{roman}. {_prose(f'r{roman}', 9)}\n[[IMG:10:{n}]]"
        for n, roman in enumerate(
            ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII"], start=1
        )
    ]
    pieces = split_section(_section("\n\n".join(steps)), 400)
    assert len(pieces) > 2
    for n, step in enumerate(steps, start=1):
        holders = [p for p in pieces if step in p.text]
        assert len(holders) == 1, n
    for piece in pieces:
        assert count_tokens(_embed(piece)) <= 400


def test_split_at_bold_sub_headings() -> None:
    parts = [f"**Part {n}**\n\n{_prose(f'p{n}', 14)}" for n in range(1, 7)]
    pieces = split_section(_section("\n\n".join(parts)), 400)
    assert len(pieces) >= 3
    for piece in pieces:
        assert count_tokens(_embed(piece)) <= 400
        assert piece.text.startswith("**Part ")  # a sub-heading stays with its text
    for part in parts:
        assert sum(part in piece.text for piece in pieces) == 1


def test_split_fallback_paragraphs_and_sentences() -> None:
    sentences = [f"Sentence {i} explains how the leave balance is worked out." for i in range(160)]
    # Paragraphs of 4 sentences, then one 60-sentence block that has no paragraph breaks.
    paragraphs = [" ".join(sentences[i : i + 4]) for i in range(0, 40, 4)]
    body = "\n\n".join([*paragraphs, " ".join(sentences[40:])])
    assert count_tokens(body) > 1800
    pieces = split_section(_section(body), 800)
    assert len(pieces) >= 3
    found = "\n".join(piece.text for piece in pieces)
    for piece in pieces:
        assert count_tokens(_embed(piece)) <= 800
        assert piece.text.rstrip().endswith(".")  # no sentence cut mid-way
    for sentence in sentences:
        assert len(re.findall(re.escape(sentence), found)) == 1
        assert any(sentence in piece.text for piece in pieces)


def test_split_long_step_by_sentences_and_keeps_markers_whole() -> None:
    sentences = [
        f"Then sentence {i} explains how the leave balance is worked out." for i in range(90)
    ]
    sentences[30] += " [[IMG:10:1]]"
    body = "1. " + " ".join(sentences)
    pieces = split_section(_section(body), 300)
    assert len(pieces) > 2
    for piece in pieces:
        assert count_tokens(_embed(piece)) <= 300
        assert piece.text.count("[[") == piece.text.count("]]")
    assert sum("[[IMG:10:1]]" in piece.text for piece in pieces) == 1


def test_split_rejects_a_budget_the_heading_path_alone_exceeds() -> None:
    with pytest.raises(ValueError):
        split_section(_section(_prose("a")), 5)


# --- note boxes and links ---------------------------------------------------------------------


def test_note_table_inlined() -> None:
    markdown = "Before.\n\n|NOTE: Leave is paid.<br>Check the rules.|\n|---|\n\nAfter."
    assert inline_note_tables(markdown) == (
        "Before.\n\nNote: Leave is paid. Check the rules.\n\nAfter."
    )


def test_note_table_with_a_note_header_row() -> None:
    markdown = "|Note|\n|---|\n|Leave is paid.|\n"
    assert inline_note_tables(markdown) == "Note: Leave is paid.\n"


def test_multi_column_tables_are_left_alone() -> None:
    table = "|Name|Value|\n|---|---|\n|A|B|"
    assert inline_note_tables(f"Text.\n\n{table}\n") == f"Text.\n\n{table}\n"


def test_document_links() -> None:
    text = (
        "Intro. Refer to the Document HBS-HRM-SOL (Eligibility Configurator) for details. "
        "Later, refer to Document HRM-HBS-PAY again.\n\n"
        "Refer to the Document HBS-HRM-SOL (Eligibility Configurator) once more."
    )
    assert find_document_links(text) == [
        (
            "HBS-HRM-SOL",
            "Refer to the Document HBS-HRM-SOL (Eligibility Configurator) for details.",
        ),
        ("HRM-HBS-PAY", "Later, refer to Document HRM-HBS-PAY again."),
    ]
    assert find_document_links("Nothing to see.") == []


def test_document_link_wrapped_or_double_spaced() -> None:
    wrapped = "Please refer to the\nDocument HBS-HRM-SOL (Eligibility Configurator) for details."
    spaced = "Please refer  to the  Document   HRM-HBS-PAY now."
    assert find_document_links(wrapped) == [("HBS-HRM-SOL", " ".join(wrapped.split()))]
    assert find_document_links(spaced) == [("HRM-HBS-PAY", " ".join(spaced.split()))]


# --- fix round 1 ------------------------------------------------------------------------------


def test_bold_number_followed_by_prose_is_text() -> None:
    toc = [TocEntry("1", "Overview", 1)]
    prose_line = "**1.5** days are credited per month, after which the balance resets to zero."
    markdown = "\n\n".join(["## **1 Overview**", _prose("a"), prose_line, _prose("b")])
    sections = _build(markdown, toc)
    assert [s.number for s in sections] == ["1"]
    assert prose_line in sections[0].body


def test_bold_number_with_bold_title_is_heading() -> None:
    toc = [TocEntry("2", "Setup", 1), TocEntry("2.1", "Leave Types", 2)]
    markdown = "\n\n".join(
        [
            "## **2 Setup**",
            _prose("a"),
            "### **2.1 Leave Types**",
            _prose("b"),
            "**2.1.1** **Eligibility**",
            _prose("c"),
        ]
    )
    sections = _build(markdown, toc)
    assert [(s.number, s.title, s.level) for s in sections] == [
        ("2", "Setup", 1),
        ("2.1", "Leave Types", 2),
        ("2.1.1", "Eligibility", 3),
    ]


@pytest.mark.parametrize(
    "line",
    [
        "**1.1** Eligibility rules",  # title not bold
        "**1.1** **Eligibility rules apply.**",  # ends like a sentence
        "**1.1** **" + " ".join(["word"] * 13) + "**",  # more than 12 words
        "### 1.1 Done!",
    ],
)
def test_beyond_toc_title_must_look_like_a_title(line: str) -> None:
    toc = [TocEntry("1", "Overview", 1)]
    markdown = "\n\n".join(["## **1 Overview**", _prose("a"), line, _prose("b")])
    assert [s.number for s in _build(markdown, toc)] == ["1"]


def test_single_part_hash_heading_matched_by_title() -> None:
    toc = [TocEntry("2", "Setup", 1), TocEntry("4", "Reports", 1)]
    markdown = "\n\n".join(["## **2 Setup**", _prose("a"), "## **3 Reports**", _prose("b")])
    sections = _build(markdown, toc)
    assert [(s.number, s.title, s.level) for s in sections] == [
        ("2", "Setup", 1),
        ("3", "Reports", 1),
    ]
    # Without a `#`, a single-part number is text.
    bold = "\n\n".join(["## **2 Setup**", _prose("a"), "**3** **Reports**", _prose("b")])
    assert [s.number for s in _build(bold, toc)] == ["2"]


def test_roman_numeral_step_pattern() -> None:
    body = "\n".join(
        [
            "Intro line.",
            "III. Tick the box.",
            "Civil. status here",
            "iv. Click Save.",
            "Mixed. case here",
        ]
    )
    assert _step_blocks(body) == [
        "Intro line.",
        "III. Tick the box.\nCivil. status here",
        "iv. Click Save.\nMixed. case here",
    ]


def test_unbroken_word_is_never_cut_inside_a_marker() -> None:
    word = "x" * 3000 + "[[IMG:10:7]]" + "y" * 3000
    for budget in (150, 400):
        pieces = split_section(_section(word), budget)
        assert len(pieces) > 1
        for piece in pieces:
            assert count_tokens(_embed(piece)) <= budget
            assert piece.text.count("[[") == piece.text.count("]]")
        assert "".join(p.text for p in pieces) == word


def test_marker_at_the_exact_middle_is_kept_whole() -> None:
    word = "x" * 2000 + "[[IMG:10:7]]" + "y" * 2000  # the middle is inside the marker
    pieces = split_section(_section(word), 300)
    assert sum("[[IMG:10:7]]" in piece.text for piece in pieces) == 1


def test_large_heading_path_still_yields_pieces_within_the_limit() -> None:
    long_title = " ".join(f"word{i}" for i in range(260))  # roughly 600 tokens with the path
    path = PREFIX + f"3 {long_title}"
    assert 500 < count_tokens(path + "\n") < 700
    steps = [f"{n}. {_prose(f'step{n}', 2)}" for n in range(1, 25)]
    pieces = split_section(_section("\n\n".join(steps), path), 800)
    assert len(pieces) > 2
    for piece in pieces:
        assert count_tokens(_embed(piece)) <= 800


def test_one_column_table_with_several_rows_is_data() -> None:
    table = "|Col|\n|---|\n|a|\n|b|\n|c|"
    assert inline_note_tables(table) == table
    assert inline_note_tables("|Note|\n|---|\n|a|\n|b|") == "|Note|\n|---|\n|a|\n|b|"


def test_question_title_is_a_heading() -> None:
    toc = [TocEntry("1", "Overview", 1), TocEntry("1.9.9", "Approvals", 3)]
    markdown = "\n\n".join(
        [
            "## **1 Overview**",
            _prose("a"),
            "**1.9.9** **Approvals**",
            _prose("b"),
            "**1.9.9.1** **What to approve?**",
            _prose("c"),
        ]
    )
    sections = _build(markdown, toc)
    assert [(s.number, s.title, s.level) for s in sections][-1] == (
        "1.9.9.1",
        "What to approve?",
        4,
    )
