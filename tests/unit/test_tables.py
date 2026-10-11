import re

import pytest

from guide_ingestor.sections import Section, count_tokens, split_section
from guide_ingestor.tables import (
    TableChunk,
    error_message_chunks,
    is_error_heading,
    normalise_table_blocks,
    section_kind,
    table_row_chunks,
    text_outside_table,
)

PATH = "PeoplesHR > Absence Management > 8 Appendix > 8.1 Error Messages"
LIMIT = 800
OTHER_TITLE = "Interview Events"  # not an error-message heading


def make_section(body: str, title: str = "Error Messages", path: str = PATH) -> Section:
    return Section("8.1", title, 2, path, body, 10, 12)


ERROR_TABLE = """\
|**Page**|**Message**|
|---|---|
|Apply Leave / Apply Bulk<br>Leave|Acting person is on leave, please select another to<br>continue.|
||Please select the Covering Employee.<br>Cannot apply for any more leave.|
||Approval Process Failed. Please Retry.|
|Define Leave Types|Leave type code already exists.|
||Entitlement cannot be negative.|
"""


def embed_tokens(chunk: TableChunk) -> int:
    return count_tokens(chunk.heading_path + "\n" + chunk.text)


# --- error messages ---------------------------------------------------------------------------


def test_error_messages_one_chunk_per_screen() -> None:
    section = make_section(ERROR_TABLE)
    assert section_kind(section, LIMIT) == "error_messages"
    chunks = error_message_chunks(section)
    assert [c.screen for c in chunks] == ["Apply Leave / Apply Bulk Leave", "Define Leave Types"]
    assert all(c.chunk_type == "error_messages" for c in chunks)
    first = chunks[0]
    assert first.heading_path == PATH + " > Apply Leave / Apply Bulk Leave"
    assert first.text == (
        "Screen: Apply Leave / Apply Bulk Leave\n"
        "Acting person is on leave, please select another to continue.\n"
        "Please select the Covering Employee.\n"
        "Cannot apply for any more leave.\n"
        "Approval Process Failed. Please Retry."
    )
    assert chunks[1].text == (
        "Screen: Define Leave Types\n"
        "Leave type code already exists.\n"
        "Entitlement cannot be negative."
    )
    assert all("|" not in c.text and "<br>" not in c.text for c in chunks)


def test_typography_normalised() -> None:
    body = (
        "|Page|Message|\n|---|---|\n|Apply Leave|Can\N{RIGHT SINGLE QUOTATION MARK}t apply "
        "\N{LEFT DOUBLE QUOTATION MARK}leave\N{RIGHT DOUBLE QUOTATION MARK} "
        "\N{EN DASH} balance is low.|\n"
    )
    [chunk] = error_message_chunks(make_section(body))
    assert chunk.text == 'Screen: Apply Leave\nCan\'t apply "leave" - balance is low.'


def test_header_variants_are_error_tables() -> None:
    for header in ("**Page**|**Message**", "Page|Message", "SCREEN | Message"):
        body = f"|{header}|\n|---|---|\n|Home|Something went wrong here.|\n"
        assert section_kind(make_section(body), LIMIT) == "error_messages"


def test_fragment_join_rule() -> None:
    body = (
        "|Page|Message|\n|---|---|\n"
        "|Home|Please check the<br>entered value<br>Done.<br>Retry later:<br>lower case start.<br>"
        "Next one|\n"
    )
    [chunk] = error_message_chunks(make_section(body))
    assert chunk.text.split("\n")[1:] == [
        "Please check the entered value",
        "Done.",
        "Retry later:",
        "lower case start.",
        "Next one",
    ]


def test_message_wrapped_across_table_rows_is_joined() -> None:
    body = (
        "|Page|Message|\n|---|---|\n"
        "|Home|Period should be within the range of|\n"
        "||@parameter days.|\n"
        "||Please check the value of|\n"
        "||the field.|\n"
        "||Done|\n"
    )
    [chunk] = error_message_chunks(make_section(body))
    assert chunk.text.split("\n")[1:] == [
        "Period should be within the range of @parameter days.",
        "Please check the value of the field.",
        "Done",
    ]


def test_highlight_tags_are_removed_from_paragraphs() -> None:
    body = ERROR_TABLE + "\n<mark>Note:</mark> <mark>Shown on network failure.</mark>\n"
    chunks = error_message_chunks(make_section(body))
    assert chunks[-1].text.split("\n")[-1] == "Note: Shown on network failure."


def test_error_message_paragraphs_continue_last_screen() -> None:
    body = ERROR_TABLE + "\nFirst message. Second message.\n"
    chunks = error_message_chunks(make_section(body))
    assert [c.screen for c in chunks] == ["Apply Leave / Apply Bulk Leave", "Define Leave Types"]
    assert chunks[1].text.split("\n")[-2:] == ["First message.", "Second message."]


def test_paragraph_sentences_split_before_upper_case_or_bracket_only() -> None:
    body = (
        "|Page|Message|\n|---|---|\n|Home|Saved.|\n\n"
        "Please select the leave From Date. Cannot edit this leave day.\n"
        "Value must be 1.5 or more. [Contact HR] for help! ok then?\n"
    )
    [chunk] = error_message_chunks(make_section(body))
    assert chunk.text.split("\n")[1:] == [
        "Saved.",
        "Please select the leave From Date.",
        "Cannot edit this leave day.",
        "Value must be 1.5 or more.",
        "[Contact HR] for help! ok then?",
    ]


def test_paragraph_before_any_table_uses_section_title() -> None:
    body = "Stray message here.\n\n" + ERROR_TABLE
    chunks = error_message_chunks(make_section(body, title="Error Messages"))
    assert chunks[0].screen == "Error Messages"
    assert chunks[0].text == "Screen: Error Messages\nStray message here."


def test_message_only_table_uses_section_title() -> None:
    body = (
        "|**Message**|\n|---|\n|Invalid employee number.|\n"
        "|Record not found.<br>Contact support.|\n"
    )
    section = make_section(body, title="Error and Information Messages")
    assert section_kind(section, LIMIT) == "error_messages"
    [chunk] = error_message_chunks(section)
    assert chunk.screen == "Error and Information Messages"
    assert chunk.heading_path == PATH + " > Error and Information Messages"
    assert chunk.text.split("\n")[1:] == [
        "Invalid employee number.",
        "Record not found.",
        "Contact support.",
    ]


def test_page_event_message_table_is_not_error_messages() -> None:
    body = (
        "|Page|Event|Message|\n|---|---|---|\n"
        "|Interview|Save|Interview saved successfully.|\n"
        "|Interview|Delete|Interview deleted.|\n"
    )
    section = make_section(body, title=OTHER_TITLE)  # not an error-message title
    assert section_kind(section, LIMIT) == "section"
    assert error_message_chunks(section) == []


def test_repeated_header_row_skipped() -> None:
    body = (
        ERROR_TABLE
        + "\nSome text between.\n\n"
        + "|**Page**|**Message**|\n|---|---|\n||Another message for the last screen.|\n"
    )
    chunks = error_message_chunks(make_section(body))
    lines = [line for c in chunks for line in c.text.split("\n")]
    assert "Page" not in lines and "Message" not in lines
    assert not any("Page" in line and "Message" in line for line in lines)
    last = chunks[-1]
    assert last.screen == "Define Leave Types"
    assert last.text.split("\n")[-2:] == [
        "Some text between.",
        "Another message for the last screen.",
    ]


def test_later_page_table_with_empty_page_cell_continues_last_screen() -> None:
    # The next page's table arrives right after the previous one, its first row acting as header.
    body = (
        "|Page|Message|\n|---|---|\n|Home|First message here.|\n"
        "||Second message here.|\n"
        "|---|---|\n"
        "||Third message here.|\n\n"
        "|Page|Message|\n|---|---|\n||Fourth message here.|\n"
    )
    [chunk] = error_message_chunks(make_section(body))
    assert chunk.screen == "Home"
    assert chunk.text.split("\n")[1:] == [
        "First message here.",
        "Second message here.",
        "Third message here.",
        "Fourth message here.",
    ]


def test_headerless_continuation_table_after_text_continues_last_screen() -> None:
    body = (
        "|Page|Message|\n|---|---|\n|Home|First message here.|\n\n"
        "Text in between.\n\n"
        "||Second message here.|\n|---|---|\n|Reports|Report not found.|\n"
    )
    chunks = error_message_chunks(make_section(body))
    assert [c.screen for c in chunks] == ["Home", "Reports"]
    assert chunks[0].text.split("\n")[1:] == [
        "First message here.",
        "Text in between.",
        "Second message here.",
    ]


def test_same_screen_name_twice_is_one_chunk() -> None:
    body = "|Page|Message|\n|---|---|\n|Home|One here.|\n|Reports|Two here.|\n|Home|Three here.|\n"
    chunks = error_message_chunks(make_section(body))
    assert [c.screen for c in chunks] == ["Home", "Reports"]
    assert chunks[0].text.split("\n")[1:] == ["One here.", "Three here."]


def test_long_screen_is_split_into_chunks_within_limit() -> None:
    rows = "".join(f"||Message number {i} " + "word " * 30 + "end.|\n" for i in range(40))
    body = "|Page|Message|\n|---|---|\n|Home|First message here.|\n" + rows
    chunks = error_message_chunks(make_section(body), max_tokens=200)
    assert len(chunks) > 1
    assert {c.screen for c in chunks} == {"Home"}
    for chunk in chunks:
        assert chunk.text.startswith("Screen: Home\n")
        assert embed_tokens(chunk) <= 200
    lines = [line for c in chunks for line in c.text.split("\n") if not line.startswith("Screen:")]
    assert len(lines) == 41


def test_error_table_wins_over_size() -> None:
    rows = "".join(f"|Screen {i}|" + "Long message words here. " * 40 + "|\n" for i in range(6))
    section = make_section("|Page|Message|\n|---|---|\n" + rows)
    assert count_tokens(section.body) > LIMIT
    assert section_kind(section, LIMIT) == "error_messages"


MERGED_CELLS = """\
|Col1|Page|Col3|Col4|Message|Col6|
|---|---|---|---|---|---|
|Apply<br>Leave|Apply|Apply|<br>|Person is on leave, please select another to||
|Apply<br>Leave|Leave|Leave|Leave|continue.|continue.|
|Apply<br>Leave|Leave|Leave||Please select the Covering Employee.||
||||<br>|The leave cannot be taken consecutively with previous||
||||<br>|leave.|leave.|
|||||Your approving person has not been set.||
|Col1|Col2|Col3|Col4|Please select the leave From Date.|Col6|
|---|---|---|---|---|---|
|||||Cannot edit this leave day.||
||Reject Leave|||Leave application rejected.||
|Define Leave Types|Define|Define||Leave type code exists.||
"""


def test_merged_cell_converter_shape() -> None:
    # The converter repeats a merged cell in every column it spans and labels bare columns ColN.
    section = make_section(MERGED_CELLS)
    assert section_kind(section, LIMIT) == "error_messages"
    chunks = error_message_chunks(section)
    assert [c.screen for c in chunks] == [
        "Apply Leave",
        "Reject Leave",
        "Define Leave Types",
    ]
    assert chunks[0].text.split("\n")[1:] == [
        "Person is on leave, please select another to continue.",
        "Please select the Covering Employee.",
        "The leave cannot be taken consecutively with previous leave.",
        "Your approving person has not been set.",
        "Please select the leave From Date.",
        "Cannot edit this leave day.",
    ]
    assert chunks[1].text.split("\n")[1:] == ["Leave application rejected."]


def test_placeholder_columns_do_not_hide_other_table_shapes() -> None:
    body = "|Col1|Page|Page|Event|Message|\n|---|---|---|---|---|\n|x|Home|Home|Save|Saved ok.|\n"
    assert section_kind(make_section(body, title=OTHER_TITLE), LIMIT) == "section"


def test_wrapped_screen_name_and_ragged_rows() -> None:
    body = "|Page|Message|\n|---|---|\n|Apply<br>Bulk   Leave|A message here.|\n|Short row only|\n"
    chunks = error_message_chunks(make_section(body))
    assert chunks[0].screen == "Apply Bulk Leave"


SPLIT_SCREEN_CELL = """\
|Col1|Page|Col3|Col4|Message|Col6|
|---|---|---|---|---|---|
|First Screen|First Screen|First Screen||Record saved.||
|<br>|Screen A / Screen B||Not configured.|Not configured.|Not configured.|
|<br>|Short Form|Short Form|Short Form|Short Form|Short Form|
||||<br>|Contact the|Contact the|
||||<br>|administrator.|administrator.|
|Last Screen|Last Screen|Last Screen||Record closed.||
"""


def test_screen_cell_split_over_two_rows_is_one_screen() -> None:
    # A two-line screen cell whose message sits between its lines: the converter makes two rows
    # and repeats the second line in every cell of the second row.
    chunks = error_message_chunks(make_section(SPLIT_SCREEN_CELL))
    assert [c.screen for c in chunks] == [
        "First Screen",
        "Screen A / Screen B Short Form",
        "Last Screen",
    ]
    assert chunks[1].text.split("\n")[1:] == [
        "Not configured.",
        "Contact the administrator.",
    ]


def test_split_screen_cell_takes_only_the_messages_of_its_own_rows() -> None:
    body = (
        "|Page|Message|\n|---|---|\n|Home|One here.|\n|Reports|Two here.|\n"
        "|Home|Three here.|\n|Settings|Settings|\n||Four here.|\n"
    )
    chunks = error_message_chunks(make_section(body))
    assert [(c.screen, c.text.split("\n")[1:]) for c in chunks] == [
        ("Home", ["One here."]),
        ("Reports", ["Two here."]),
        ("Home Settings", ["Three here.", "Four here."]),
    ]


# --- error-message sections without an error table (owner decision 2026-10-11) ---------------


@pytest.mark.parametrize(
    "title",
    [
        "Error and Information Messages",
        "Error and Alert Messages",
        "Error and Alert Message",
        "System Messages",
        "Error Messages",
        "**ERROR  MESSAGES**",
        "Validation Messages",
        "Error & Warning Messages",
    ],
)
def test_error_message_headings(title: str) -> None:
    assert is_error_heading(title)
    assert section_kind(make_section("A short line of text.", title=title), LIMIT) == (
        "error_messages"
    )


@pytest.mark.parametrize(
    "title",
    [
        "Errors & Warnings",  # a screen tab described in prose
        "Messages",
        "Module Validations",
        "Oral Warning",
        "Email Alerts",
        "Error Codes",
        "Sending Messages to Employees",
        OTHER_TITLE,
    ],
)
def test_other_headings_are_not_error_message_headings(title: str) -> None:
    assert not is_error_heading(title)


def listed(body: str, title: str = "Error and Information Messages") -> list[TableChunk]:
    return error_message_chunks(make_section(body, title=title))


def test_lines_without_a_table_are_messages_of_the_section_title() -> None:
    body = (
        "**Page Message**\n\n"
        "Leave type code already exists.\n\n"
        "Entitlement cannot be negative.\n"
        "Please select a leave\n"
        "type.\n"
        "{0} is required. Contact the [[IMG:9:1]] administrator.\n\n"
        "Message\n\n"
        "**Note:** Messages show at the top of the screen.\n"
    )
    [chunk] = listed(body)
    assert chunk.screen == "Error and Information Messages"
    assert chunk.heading_path == PATH + " > Error and Information Messages"
    assert chunk.text.split("\n") == [
        "Screen: Error and Information Messages",
        "Leave type code already exists.",
        "Entitlement cannot be negative.",
        "Please select a leave type.",  # a wrapped line is joined (lower-case rule)
        "{0} is required.",
        "Contact the administrator.",
        "Note: Messages show at the top of the screen.",  # one line, not split into messages
    ]


def test_bold_and_hash_sub_headings_name_the_screens() -> None:
    body = (
        "**Leave Application**\n"
        "Leave balance is not sufficient.\n"
        "### Leave Cancellation\n"
        "The leave is already cancelled.\n"
        "**The leave is approved.**\n"
    )
    chunks = listed(body)
    assert [(c.screen, c.text.split("\n")[1:]) for c in chunks] == [
        ("Leave Application", ["Leave balance is not sufficient."]),
        ("Leave Cancellation", ["The leave is already cancelled.", "The leave is approved."]),
    ]
    assert chunks[0].heading_path == PATH + " > Leave Application"


def test_a_message_column_table_keeps_its_other_cells_as_a_line() -> None:
    body = (
        "|Reference|Event|Message|\n|---|---|---|\n"
        "|R1|On save|Record saved successfully.|\n"
        "|R2|On delete|Record deleted.<br>Refresh the list.|\n"
    )
    [chunk] = listed(body, title="System Messages")
    assert chunk.text.split("\n")[1:] == [
        "R1 On save",
        "Record saved successfully.",
        "R2 On delete",
        "Record deleted.",
        "Refresh the list.",
    ]


def test_a_page_cell_names_the_screen() -> None:
    body = (
        "|Page|Event|Message|\n|---|---|---|\n"
        "|Interview|Save|Interview saved successfully.|\n"
        "||Delete|Interview deleted.|\n"
        "|Offer|Send|Offer sent to the candidate.|\n"
    )
    chunks = listed(body, title="Error and Alert Messages")
    assert [(c.screen, c.text.split("\n")[1:]) for c in chunks] == [
        ("Interview", ["Save", "Interview saved successfully.", "Delete", "Interview deleted."]),
        ("Offer", ["Send", "Offer sent to the candidate."]),
    ]


def test_a_header_only_table_and_the_text_after_it() -> None:
    """The converter's usual shape: a placeholder header, the real header as a row, then text."""
    body = (
        "|Col4|Col6|\n|---|---|\n|**Page**|**Message**|\n\n"
        "Leave Application\n\n"
        "Leave balance is not sufficient.\n"
        "|One message in a one-cell row.|\n|Another message in a row.|\n"
    )
    [chunk] = listed(body)
    assert chunk.text.split("\n")[1:] == [
        "Leave Application",  # a plain screen-name line is not told apart from a message
        "Leave balance is not sufficient.",
        "One message in a one-cell row.",
        "Another message in a row.",
    ]


def test_an_error_heading_with_only_column_labels_has_no_chunks() -> None:
    assert listed("**Page Message**\n\nMessage\n") == []


def test_an_error_table_section_keeps_the_table_reading() -> None:
    """With an error table the rows decide, whatever the title (Appendix A of the sample)."""
    section = make_section(ERROR_TABLE, title="Error and Information Messages")
    assert [c.screen for c in error_message_chunks(section)] == [
        "Apply Leave / Apply Bulk Leave",
        "Define Leave Types",
    ]


# --- large tables -----------------------------------------------------------------------------

HEADER = "|**Parameter Name**|**Description**|**Result**|**If Null Value**|"
SEPARATOR = "|---|---|---|---|"


def parameter_rows(count: int, words: int = 30) -> list[str]:
    return [
        f"|PARAM_{i:03d}|Controls option number {i} of the leave policy "
        + "and applies to every employee " * (words // 6)
        + f"<br>second line {i}|Yes or No|Treated as No|"
        for i in range(count)
    ]


def parameter_table(count: int, words: int = 30) -> str:
    return "\n".join([HEADER, SEPARATOR, *parameter_rows(count, words)]) + "\n"


def make_table_section(body: str) -> Section:
    return Section("7", "Leave Entitlement Parameters", 1, PATH, body, 136, 140)


def test_large_table_split_with_header_repeated() -> None:
    section = make_table_section(parameter_table(40))
    assert count_tokens(section.body) > LIMIT
    assert section_kind(section, LIMIT) == "table_rows"
    chunks = table_row_chunks(section, LIMIT)
    assert len(chunks) >= 4
    for chunk in chunks:
        assert chunk.chunk_type == "table_rows"
        assert chunk.screen is None
        assert chunk.heading_path == PATH
        lines = chunk.text.split("\n")
        assert lines[:2] == [HEADER, SEPARATOR]
        assert 1 <= len(lines) - 2 <= 10
        assert embed_tokens(chunk) <= LIMIT
    rows = [line for c in chunks for line in c.text.split("\n")[2:]]
    assert rows == parameter_rows(40)


def test_group_is_cut_at_ten_rows_when_rows_are_short() -> None:
    rows = [f"|P{i}|d|r|n|" for i in range(25)]
    table = "\n".join([HEADER, SEPARATOR, *rows]) + "\n"
    # With a lot of prose around it, the table is not the main content: ordinary section.
    prose = make_table_section(table + "Padding sentence here. " * 120)
    assert section_kind(prose, LIMIT) == "section"
    only = make_table_section(table)
    assert section_kind(only, 150) == "table_rows"
    sizes = [len(c.text.split("\n")) - 2 for c in table_row_chunks(only, 150)]
    assert sizes == [10, 10, 5]


def test_repeated_header_and_separator_rows_inside_table_are_dropped() -> None:
    rows = parameter_rows(30)
    body = "\n".join([HEADER, SEPARATOR, *rows[:15], "", HEADER, SEPARATOR, *rows[15:]]) + "\n"
    chunks = table_row_chunks(make_table_section(body), LIMIT)
    got = [line for c in chunks for line in c.text.split("\n")[2:]]
    assert got == rows


def test_small_table_stays_section() -> None:
    section = make_table_section(parameter_table(3, words=6))
    assert count_tokens(section.body) < LIMIT
    assert section_kind(section, LIMIT) == "section"
    assert table_row_chunks(section, LIMIT) == []


def test_mostly_prose_with_a_table_stays_section() -> None:
    prose = "This paragraph explains the leave policy in some detail. " * 90
    section = make_table_section(prose + "\n\n" + parameter_table(5, words=12))
    assert count_tokens(section.body) > LIMIT
    assert section_kind(section, LIMIT) == "section"


def test_table_with_some_prose_is_table_rows_and_prose_is_kept_aside() -> None:
    intro = "The parameters below control how entitlements are calculated."
    outro = "Contact support if a parameter is missing."
    section = make_table_section(f"{intro}\n\n{parameter_table(40)}\n{outro}\n")
    assert section_kind(section, LIMIT) == "table_rows"
    chunks = table_row_chunks(section, LIMIT)
    assert all(intro not in c.text and outro not in c.text for c in chunks)
    residual = text_outside_table(section)
    assert residual is not None
    assert residual.heading_path == section.heading_path
    assert residual.body.split("\n\n")[0] == intro
    assert residual.body.strip().endswith(outro)
    assert "PARAM_" not in residual.body
    assert split_section(residual, LIMIT)  # goes through the ordinary splitter


def test_no_outside_text_means_no_residual_section() -> None:
    assert text_outside_table(make_table_section(parameter_table(40))) is None


def test_single_row_over_limit_is_split_by_sentences() -> None:
    sentences = [f"Sentence number {i} explains one rule of the policy." for i in range(60)]
    big = f"|PARAM_BIG|{' '.join(sentences)}|Yes or No|Treated as No|"
    rows = [*parameter_rows(5, words=12), big, *parameter_rows(3, words=12)]
    section = make_table_section("\n".join([HEADER, SEPARATOR, *rows]) + "\n")
    chunks = table_row_chunks(section, 300)
    assert chunks
    for chunk in chunks:
        assert chunk.text.startswith(HEADER + "\n" + SEPARATOR + "\n")
        assert embed_tokens(chunk) <= 300
    pattern = re.compile(r"\|PARAM_BIG\|(.*)\|Yes or No\|Treated as No\|")
    parts = [
        m[1] for c in chunks for line in c.text.split("\n")[2:] if (m := pattern.fullmatch(line))
    ]
    assert len(parts) > 1
    assert " ".join(parts).split() == " ".join(sentences).split()
    for sentence in sentences:  # every sentence stays whole inside one piece
        assert sum(sentence in part for part in parts) == 1


def test_unsplittable_row_is_still_emitted() -> None:
    body = "\n".join([HEADER, SEPARATOR, "|P|" + "x" * 3000 + "|r|n|", "|Q|short|r|n|"]) + "\n"
    chunks = table_row_chunks(make_table_section(body), 100)
    assert any("x" * 3000 in c.text for c in chunks)
    assert any("|Q|short|r|n|" in c.text for c in chunks)


@pytest.mark.parametrize("body", ["", "No table here at all, just words in a section body."])
def test_no_table_no_chunks(body: str) -> None:
    section = make_section(body, title=OTHER_TITLE)
    assert section_kind(section, LIMIT) == "section"
    assert error_message_chunks(section) == []
    assert table_row_chunks(section, LIMIT) == []
    assert text_outside_table(section) is None


# --- column collapse (R21) --------------------------------------------------------------------

PAGE_TABLE = """\
|Col1|Page|Col3|Col4|Message|Col6|
|---|---|---|---|---|---|
|Apply Leave|Apply Leave|Apply Leave||Person is on leave.||
||||<br>|Another message here.|Another message here.|
|Define Leave Types|Define Leave Types|Define Leave Types||Code already exists.||
"""

PARAMETER_TABLE = """\
|Parameter Name|Col2|Col3|Description|Col5|Col6|Result|Col8|Col9|Col10|If Null Value|Col12|
|---|---|---|---|---|---|---|---|---|---|---|---|
|Parameter Name|Parameter Name|Parameter Name|Description|Description|Description|Result|Result|Result|<br>|If Null Value|If Null Value|
||@LeaveGroupCode@|||Select leave group code||||||||
|@YearlyBalance@|@YearlyBalance@|@YearlyBalance@|<br>|Checks the balance|<br>|Display||||Treated as zero||
||@LeaveYear@|||Select leave year||||||||
"""  # noqa: E501


def widths(markdown: str) -> list[int]:
    return [len(line.strip()[1:-1].split("|")) for line in markdown.strip().split("\n")]


def words(markdown: str) -> set[str]:
    found = re.findall(r"[A-Za-z@_]+", markdown.replace("<br>", " "))
    return {word for word in found if word != "Col"}


def test_page_table_six_columns_become_page_and_message() -> None:
    result = normalise_table_blocks(PAGE_TABLE)
    assert result.strip().split("\n") == [
        "|Page|Message|",
        "|---|---|",
        "|Apply Leave|Person is on leave.|",
        "||Another message here.|",
        "|Define Leave Types|Code already exists.|",
    ]


def test_parameter_table_twelve_columns_become_four_and_repeated_header_is_removed() -> None:
    assert set(widths(PARAMETER_TABLE)) == {12}
    result = normalise_table_blocks(PARAMETER_TABLE)
    assert result.strip().split("\n") == [
        "|Parameter Name|Description|Result|If Null Value|",
        "|---|---|---|---|",
        "|@LeaveGroupCode@|Select leave group code|||",
        "|@YearlyBalance@|Checks the balance|Display|Treated as zero|",
        "|@LeaveYear@|Select leave year|||",
    ]
    assert set(widths(result)) == {4}


def test_column_with_distinct_values_is_kept() -> None:
    body = "|Name|Code|Note|\n|---|---|---|\n|Annual|A1|Paid|\n|Sick|S1|Unpaid|\n"
    assert normalise_table_blocks(body) == body


def test_column_is_kept_when_one_row_differs_from_its_neighbour() -> None:
    body = "|Name|Alias|\n|---|---|\n|Annual|Annual|\n|Sick|Illness|\n"
    assert normalise_table_blocks(body) == body


def test_collapse_keeps_every_word() -> None:
    for table in (PAGE_TABLE, PARAMETER_TABLE):
        assert words(table) <= words(normalise_table_blocks(table))


def test_normalise_table_blocks_is_idempotent() -> None:
    for table in (PAGE_TABLE, PARAMETER_TABLE, ERROR_TABLE, MERGED_CELLS):
        once = normalise_table_blocks(table)
        assert normalise_table_blocks(once) == once


def test_text_around_tables_is_untouched() -> None:
    body = "Intro line.\n\n" + PAGE_TABLE + "\nClosing line.\n"
    result = normalise_table_blocks(body)
    assert result.startswith("Intro line.\n\n|Page|Message|")
    assert result.endswith("\nClosing line.\n")


def test_pages_of_different_widths_in_one_block_collapse_separately() -> None:
    body = (
        "|Name|Col2|Value|Col4|\n|---|---|---|---|\n"
        "|P1|P1|Alpha text.|Alpha text.|\n"
        "|P2|P2|Beta text.|Beta text.|\n"
        "|Name|Col2|Col3|Value|Col5|Col6|\n|---|---|---|---|---|---|\n"
        "|P3|P3|P3|Gamma text.|Gamma text.|Gamma text.|\n"
    )
    assert normalise_table_blocks(body) == (
        "|Name|Value|\n|---|---|\n|P1|Alpha text.|\n|P2|Beta text.|\n"
        "|Name|Value|\n|---|---|\n|P3|Gamma text.|\n"
    )


def test_ragged_block_is_left_alone() -> None:
    body = "|A|B|\n|---|---|\n|x|y|z|\n"
    assert normalise_table_blocks(body) == body


def test_table_without_separator_is_left_alone() -> None:
    body = "|Col1|Page|\n|x|x|\n"
    assert normalise_table_blocks(body) == body


def test_collapse_can_bring_a_table_under_the_limit() -> None:
    rows = "".join(f"|P{i}|P{i}|P{i}|P{i}|Some value text {i}.|\n" for i in range(30))
    section = make_table_section("|Name|Col2|Col3|Col4|Value|\n|---|---|---|---|---|\n" + rows)
    assert count_tokens(section.body) > 400
    assert section_kind(section, 400) == "section"


def test_table_row_chunks_use_the_collapsed_table() -> None:
    rows = "".join(
        f"|P{i}|P{i}|P{i}|Describes parameter {i} here.|Describes parameter {i} here.||\n"
        for i in range(30)
    )
    body = "|Name|Col2|Col3|Description|Col5|Col6|\n|---|---|---|---|---|---|\n" + rows
    section = make_table_section(body)
    chunks = table_row_chunks(section, 200)
    assert chunks
    assert all(c.text.startswith("|Name|Description|\n|---|---|\n") for c in chunks)
    assert [line for c in chunks for line in c.text.split("\n")[2:]] == [
        f"|P{i}|Describes parameter {i} here.|" for i in range(30)
    ]


def test_table_row_chunks_of_non_table_section_is_empty() -> None:
    section = make_table_section("Plain text. " * 400)
    assert section_kind(section, LIMIT) == "section"
    assert table_row_chunks(section, LIMIT) == []
