from guide_ingestor.outline import (
    BodyRange,
    TocEntry,
    body_pages,
    clean_markdown,
    doc_code_from_pages,
    document_versions,
    find_body,
    heading_match,
    parse_printed_toc,
)
from guide_ingestor.pdf_parse import ParsedDocument, ParsedPage

RULE = "_" * 60
CODE = "HRM-HBS-XYZ-UGD"


def _page(number: int, markdown: str = "", text: str = "") -> ParsedPage:
    return ParsedPage(number=number, markdown=markdown, text=text, images=())


def _doc(*pages: ParsedPage) -> ParsedDocument:
    return ParsedDocument(pages=pages)


def _furniture(number: int, total: int = 9) -> tuple[str, str]:
    header = f"{RULE}\n{CODE}\n\n"
    footer = f"\n\n{RULE}\n{CODE}    External | Confidential    Page {number} of {total}\n"
    return header, footer


def _guide_page(number: int, body: str) -> ParsedPage:
    header, footer = _furniture(number)
    return _page(number, header + body + footer)


TOC_TEXT = (
    "Table of Contents\n1 \nOverview ......... 7\n2.1 \nSetup ....... 9\nFigure 1: Flow ..... 8\n"
)


def _front_matter() -> list[ParsedPage]:
    return [
        _page(1, "**Cover**", "PeoplesHR\nUser Guide\nV 2.5.1\nVersion 10\n"),
        _guide_page(2, "Copyright text"),
        _guide_page(3, "# **Your Feedback**\n\nTell us."),
        _page(4, f"{RULE}\n{CODE}\n\n# **Table of Contents**\n", TOC_TEXT),
    ]


# --- clean_markdown ---------------------------------------------------------------------------


def test_clean_strips_header_footer() -> None:
    markdown = (
        f"{RULE}\n{CODE}\n\nFirst body line.\n\n"
        f"{RULE} {CODE}    Page 3 of 9\n"
        "Second body line.\nPage 4 of 9\nExternal | Confidential\n"
        "[[IMG:3:1]]\n"
    )
    assert clean_markdown(markdown, CODE) == "First body line.\n\nSecond body line.\n[[IMG:3:1]]"


def test_clean_strips_the_other_prefix_of_the_code() -> None:
    markdown = "HBS-HRM-XYZ-UGD\nBody\nHBS-HRM-XYZ-UGD   Page 2 of 5\n"
    assert clean_markdown(markdown, "HRM-HBS-XYZ-UGD") == "Body"


def test_clean_without_a_doc_code_still_strips_guide_code_lines() -> None:
    assert clean_markdown(f"{CODE}\nBody", None) == "Body"


def test_clean_collapses_blank_runs() -> None:
    assert clean_markdown("a\n\n\n\n\nb", None) == "a\n\nb"


def test_clean_unwraps_fences_and_list_numbers() -> None:
    markdown = (
        "```\nNOTE: keep this line\n[[IMG:5:1]]\n```\n"
        "```text\nanother\n```\n"
        "_2._ Click on the **Get Employees** button\n"
        "**3.** Press **Save**\n"
        "  _10._ Indented\n"
        "1. Already plain\n"
        "_not a number_ stays\n"
    )
    assert clean_markdown(markdown, None) == (
        "NOTE: keep this line\n[[IMG:5:1]]\nanother\n"
        "2. Click on the **Get Employees** button\n"
        "3. Press **Save**\n"
        "  10. Indented\n"
        "1. Already plain\n"
        "_not a number_ stays"
    )


# --- doc_code_from_pages ----------------------------------------------------------------------


def test_doc_code_is_the_most_common_header_code() -> None:
    doc = _doc(
        _page(1, "cover"),
        _page(2, f"{RULE}\nHBS-HRM-XYZ-UGD\n\ntext"),
        _page(3, f"{RULE}\nHRM-HBS-XYZ-UGD\n\ntext"),
        _page(4, f"{RULE}\nHRM-HBS-XYZ-UGD\n\ntext"),
        _page(5, f"{RULE}\nHBS-HRM-OTHER-UGD\n\ntext"),
    )
    assert doc_code_from_pages(doc) == "HRM-HBS-XYZ-UGD"


def test_doc_code_from_the_plain_text_header() -> None:
    header = f"{RULE} \n \n{RULE} \n{CODE} \n"
    doc = _doc(
        _page(1, "cover"),
        _page(2, f"{RULE}\n\nCopyright", header + "Copyright"),
        _page(3, f"{RULE}\n\n## **Table of Contents**", header + "Table of Contents"),
    )
    assert doc_code_from_pages(doc) == CODE
    assert doc_code_from_pages(doc) == CODE


def test_doc_code_missing() -> None:
    assert doc_code_from_pages(_doc(_page(1, "cover"), _page(2, "plain text"))) is None


# --- parse_printed_toc ------------------------------------------------------------------------


def test_parse_printed_toc() -> None:
    doc = _doc(_page(1), _page(2, text=TOC_TEXT))
    assert parse_printed_toc(doc) == [TocEntry("1", "Overview", 1), TocEntry("2.1", "Setup", 2)]


def test_parse_printed_toc_inline_and_mixed() -> None:
    text = (
        "Contents\n"
        "1 \nIntroduction ........ 3\n"
        "1.1 Module Flowchart ....... 5\n"
        "2 Setup . . . . . 9\n"
        "2.1 \nUser Roles .......... 10\n"
        "2.1.1 Admin Role .... 11\n"
        "Version 2.0 notes ....... 12\n"
    )
    assert parse_printed_toc(_doc(_page(1), _page(2, text=text))) == [
        TocEntry("1", "Introduction", 1),
        TocEntry("1.1", "Module Flowchart", 2),
        TocEntry("2", "Setup", 1),
        TocEntry("2.1", "User Roles", 2),
        TocEntry("2.1.1", "Admin Role", 3),
        TocEntry(None, "Version 2.0 notes", 1),
    ]


def test_parse_printed_toc_unnumbered() -> None:
    text = "Table of Contents\nOverview ........ 4\nWeb Payroll Life Cycle ...... 6\n"
    assert parse_printed_toc(_doc(_page(1), _page(2, text=text))) == [
        TocEntry(None, "Overview", 1),
        TocEntry(None, "Web Payroll Life Cycle", 1),
    ]


def test_parse_printed_toc_stops_at_the_list_of_figures() -> None:
    text = (
        "Table of Contents\n1 \nOverview ..... 4\n"
        "Table of Figures\nFigure 1.1: Flow ..... 5\nSome caption ..... 6\n"
    )
    assert parse_printed_toc(_doc(_page(1), _page(2, text=text))) == [TocEntry("1", "Overview", 1)]


def test_parse_printed_toc_continues_on_following_pages_until_entries_stop() -> None:
    doc = _doc(
        _page(1),
        _page(2, text="Table of Contents\n1 \nOverview ..... 4\n"),
        _page(3, text="2 \nSetup ..... 9\nHRM-HBS-XYZ-UGD    Page 3 of 9\n"),
        _page(4, text="1 Overview\nThis page is the body ..... and has no entries.\n"),
    )
    assert parse_printed_toc(doc) == [TocEntry("1", "Overview", 1), TocEntry("2", "Setup", 1)]


def test_parse_printed_toc_absent() -> None:
    assert parse_printed_toc(_doc(_page(1), _page(2, text="Just text\n1 Heading\n"))) == []


# --- heading_match (R16) ----------------------------------------------------------------------

NUMBERED = [
    TocEntry("1", "Introduction", 1),
    TocEntry("2", "Absence Management Module", 1),
    TocEntry("2.3.1", "Administration Section Flowchart", 3),
    TocEntry("3", "A Very Long Title That Wraps Over Two Lines", 1),
]


def test_heading_match_numbered_forms() -> None:
    assert heading_match("## **2 Absence Management Module**", NUMBERED) == NUMBERED[1]
    assert heading_match("**2.3.1** **Administration Section Flowchart**", NUMBERED) == NUMBERED[2]
    assert heading_match("_2.3.1_ Administration Section Flowchart", NUMBERED) == NUMBERED[2]


def test_heading_match_compares_only_the_first_four_title_words() -> None:
    assert heading_match("### **3 A Very Long Title**", NUMBERED) == NUMBERED[3]
    assert heading_match("3 A Very Short Title", NUMBERED) is None


def test_heading_match_list_form_needs_the_exact_title() -> None:
    toc = [TocEntry("1", "Overview", 1)]
    assert heading_match("1. Overview of the screen", toc) is None
    assert heading_match("**1 Overview**", toc) == toc[0]
    assert heading_match("1. Overview", toc) == toc[0]
    assert heading_match("1 Overview of the screen", toc) == toc[0]


def test_heading_match_list_step_is_not_a_heading() -> None:
    assert heading_match("1. The **Configure Leave Rules** screen opens", NUMBERED) is None
    assert heading_match("1 The Configure Leave Rules screen opens", NUMBERED) is None
    assert heading_match("1. Introduction", NUMBERED) == NUMBERED[0]
    assert heading_match("2 Absence", NUMBERED) is None


def test_heading_match_normalises_typography_and_case() -> None:
    toc = [TocEntry("4", "Employee\u2019s Leave \u2013 Rules", 1)]
    assert heading_match("4 EMPLOYEE'S   leave - rules", toc) == toc[0]


def test_heading_match_unnumbered_by_title() -> None:
    toc = [TocEntry(None, "Overview", 1), TocEntry(None, "Web Payroll Life Cycle", 1)]
    assert heading_match("## **Overview**", toc) == toc[0]
    assert heading_match("**Web Payroll  Life Cycle**", toc) == toc[1]
    assert heading_match("Overview of the module", toc) is None
    assert heading_match("1 Overview", toc) is None


# --- find_body / body_pages -------------------------------------------------------------------


def _toc() -> list[TocEntry]:
    return [TocEntry("1", "Overview", 1), TocEntry("2.1", "Setup", 2)]


def _body_doc() -> ParsedDocument:
    return _doc(
        *_front_matter(),
        _guide_page(5, "# **1 Overview**\n\nOverview text.\n\n![x]"),
        _guide_page(6, "## **2.1 Setup**\n\nSetup text."),
        _guide_page(
            7,
            "# **Change Control**\n\n| Version | Date | Description | Author |\n"
            "|---|---|---|---|\n| 1.0 | 2026-01-01 | First | Jane Staff |\n",
        ),
    )


def test_find_body_skips_front_matter_and_change_control() -> None:
    doc = _body_doc()
    body = find_body(doc, _toc())
    assert (body.first_page, body.last_page) == (5, 6)
    assert body.first_heading == "# **1 Overview**"
    assert body.start_from_contents is True
    assert body.cut_heading is not None
    assert body.cut_heading.strip("#* ") == "Change Control"
    text = "\n".join(page for _, page in body_pages(doc, body, CODE))
    assert "Jane Staff" not in text
    assert "Author" not in text


def test_find_body_without_toc() -> None:
    doc = _doc(
        _page(1, "# **Cover Title**"),
        _guide_page(2, "# **Copyright**\n\nrights"),
        _guide_page(3, "# **Your Feedback**"),
        _guide_page(4, "text before a heading\n\n## **Using the App**\n\nSteps."),
        _guide_page(5, "More steps."),
    )
    body = find_body(doc, [])
    assert (body.first_page, body.last_page) == (4, 5)
    assert body.first_heading == "## **Using the App**"
    assert body.start_from_contents is False
    assert body.cut_heading is None
    pages = body_pages(doc, body, CODE)
    assert pages[0][1].startswith("## **Using the App**")
    assert "text before a heading" not in pages[0][1]


def test_find_body_with_unnumbered_toc() -> None:
    toc_text = "Table of Contents\nOverview ..... 4\nWeb Payroll Life Cycle ..... 6\n"
    doc = _doc(
        _page(1, "**Cover**"),
        _page(2, "# **Table of Contents**", toc_text),
        _guide_page(3, "# **Your Feedback**\n\nTell us."),
        _guide_page(4, "Some intro words\n\n## **Overview**\n\nText."),
        _guide_page(5, "### **Web Payroll Life Cycle**\n\nText."),
    )
    toc = parse_printed_toc(doc)
    body = find_body(doc, toc)
    assert (body.first_page, body.last_page) == (4, 5)
    assert body.first_heading == "## **Overview**"


def test_find_body_bold_only_first_heading() -> None:
    doc = _body_doc()
    page = _guide_page(5, "Intro words.\n\n**1** **Overview**\n\nText.")
    doc = ParsedDocument(pages=(*doc.pages[:4], page, *doc.pages[5:]))
    body = find_body(doc, _toc())
    assert body.first_page == 5
    assert body.first_heading == "**1** **Overview**"
    assert body_pages(doc, body, CODE)[0][1] == "**1** **Overview**\n\nText."


def test_find_body_ignores_a_list_step_that_looks_like_the_first_heading() -> None:
    doc = _body_doc()
    page = _guide_page(5, "1. Click Save on the form\n")
    doc = ParsedDocument(pages=(*doc.pages[:4], page, *doc.pages[5:]))
    # page 5 holds a list step, not the heading of "1 Overview": no match, so the first
    # markdown heading after the contents (page 6) starts the body
    assert find_body(doc, _toc()).first_page == 6


def test_change_control_not_marked_as_heading() -> None:
    doc = _doc(
        *_front_matter(),
        _guide_page(5, "# **1 Overview**\n\nText."),
        _guide_page(6, "**Change Control**\n\n| Version | Author |\n|---|---|\n| 1 | Jane Staff |"),
    )
    body = find_body(doc, _toc())
    assert (body.first_page, body.last_page) == (5, 5)
    assert body.cut_heading == "**Change Control**"


def test_change_control_alternative_names_and_pipes() -> None:
    for name in (
        "Revision History",
        "document history",
        "Document Change History",
        "| Change History |",
    ):
        doc = _doc(
            *_front_matter(),
            _guide_page(5, f"# **1 Overview**\n\nText.\n\n## {name}\n\nJane Staff"),
        )
        body = find_body(doc, _toc())
        assert body.last_page == 5
        pages = body_pages(doc, body, CODE)
        assert pages == [(5, "# **1 Overview**\n\nText.")]


def test_body_pages_cut_at_change_control_mid_page() -> None:
    doc = _doc(
        *_front_matter(),
        _guide_page(5, "# **1 Overview**\n\nFirst."),
        _guide_page(6, "Last body text.\n\n**Change Control**\n\nJane Staff, John Doe"),
    )
    body = find_body(doc, _toc())
    assert (body.first_page, body.last_page) == (5, 6)
    assert body_pages(doc, body, CODE) == [
        (5, "# **1 Overview**\n\nFirst."),
        (6, "Last body text."),
    ]


def test_find_body_change_control_at_top_of_a_page_ends_on_the_previous_page() -> None:
    doc = _doc(
        *_front_matter(),
        _guide_page(5, "# **1 Overview**\n\nText."),
        _guide_page(6, "# **Change Control**\n\nJane Staff"),
        _guide_page(7, "| 2.0 | Jane Staff |"),
    )
    assert find_body(doc, _toc()).last_page == 5


def test_change_control_on_the_first_body_page_after_the_heading() -> None:
    doc = _doc(
        *_front_matter(),
        _guide_page(5, "# **1 Overview**\n\nText.\n\n# **Change Control**\n\nJane Staff"),
    )
    body = find_body(doc, _toc())
    assert (body.first_page, body.last_page) == (5, 5)
    assert body_pages(doc, body, CODE) == [(5, "# **1 Overview**\n\nText.")]


def test_find_body_when_the_first_toc_heading_is_missing_uses_the_first_heading() -> None:
    doc = _doc(
        *_front_matter(),
        _guide_page(5, "## **Using Things**\n\nText."),
    )
    body = find_body(doc, _toc())
    assert (body.first_page, body.first_heading) == (5, "## **Using Things**")
    assert body.start_from_contents is False  # the fallback is reported (decision 59)


def test_body_range_is_frozen() -> None:
    body = BodyRange(first_page=1, last_page=2, cut_heading=None, first_heading=None)
    assert body.last_page == 2


# --- document_versions ------------------------------------------------------------------------


def test_document_versions() -> None:
    doc = _doc(
        _page(1, text="PeoplesHR\nUser Guide\nVersion 10\n"),
        _page(2, text="Copyright\nDocument V 2.5.1\n"),
        _page(3, text="V 9.9.9 and Version 99 later"),
    )
    assert document_versions(doc) == {
        "document_version": "V 2.5.1",
        "product_version": "Version 10",
    }


def test_document_version_from_the_sentence() -> None:
    doc = _doc(
        _page(1, text="Payroll\nVersion 10\n"),
        _page(2, text="The version of this document is 1.3.2\nCopyright"),
    )
    assert document_versions(doc) == {
        "document_version": "V 1.3.2",
        "product_version": "Version 10",
    }
    both = _doc(_page(1, text="V 2.5.1"), _page(2, text="The version of this document is 1.3.2"))
    assert document_versions(both) == {"document_version": "V 2.5.1"}


def test_document_versions_missing_keys_are_omitted() -> None:
    assert document_versions(_doc(_page(1, text="Just a title"))) == {}
    assert document_versions(_doc(_page(1, text="Version 10.2"))) == {
        "product_version": "Version 10.2"
    }


# --- R17: revision history hidden in a table ---------------------------------------------------


def _doc_with_last_page(markdown: str, text: str = "") -> ParsedDocument:
    return _doc(
        *_front_matter(),
        _guide_page(5, "# **1 Overview**\n\nOverview text."),
        _page(6, markdown, text),
    )


def _body_text(doc: ParsedDocument) -> str:
    body = find_body(doc, _toc())
    return "\n".join(page for _, page in body_pages(doc, body, CODE))


def test_revision_heading_swallowed_into_a_table_header_row() -> None:
    table = (
        "|Change|Col2|Col3|Control|Col5|\n|---|---|---|---|---|\n"
        "|**Version**|**Version**|**Date**|**Description**|**Author**<br>|\n"
        "|1.0.0|1.0.0|31/03/2016|First|Jane Staff|\n"
    )
    doc = _doc_with_last_page(f"{RULE}\n\n{table}", "Change Control \n")
    assert find_body(doc, _toc()).last_page == 5
    text = _body_text(doc)
    assert "Overview text." in text
    assert "Jane Staff" not in text
    assert "31/03/2016" not in text


def test_revision_heading_in_two_header_cells_mid_page() -> None:
    table = (
        "|Change|Control|Col3|\n|---|---|---|\n"
        "|**Version**|**Date**|**Author**|\n|1.0|2016|Jane Staff|\n"
    )
    doc = _doc_with_last_page(f"Last body words.\n\n{table}")
    body = find_body(doc, _toc())
    assert body.last_page == 6
    text = _body_text(doc)
    assert "Last body words." in text
    assert "Jane Staff" not in text
    assert "Version" not in text


def test_version_author_table_without_a_heading() -> None:
    table = (
        "|**Version**|Date|Description|**Author**<br>|\n"
        "|---|---|---|---|\n|1.0|2016|First|Jane Staff|\n"
    )
    doc = _doc_with_last_page(f"Closing words.\n\n{table}\nTrailing note")
    text = _body_text(doc)
    assert "Closing words." in text
    assert "Jane Staff" not in text
    assert "Version" not in text
    assert "Trailing note" not in text


def test_version_author_table_found_below_a_garbled_header_row() -> None:
    table = (
        "|a|b|c|d|\n|---|---|---|---|\n"
        "|Version|Date|Description|Author|\n"
        "|1.0|2016|First|Jane Staff|\n"
    )
    text = _body_text(_doc_with_last_page(f"Closing words.\n\n{table}"))
    assert "Closing words." in text
    assert "Jane Staff" not in text


def test_plain_text_safety_net_ends_the_body_before_the_page() -> None:
    doc = _doc_with_last_page(
        "1.0.0 31/03/2016 Jane Staff first release", "x\nChange Control \ny\n"
    )
    body = find_body(doc, _toc())
    assert body.last_page == 5
    assert "Jane Staff" not in _body_text(doc)


def test_ordinary_tables_do_not_end_the_body() -> None:
    table = "|Option|Change|\n|---|---|\n|A|Version of the form|\n|B|Author field|\n"
    doc = _doc_with_last_page(f"Words.\n\n{table}")
    assert find_body(doc, _toc()).last_page == 6
    assert "Author field" in _body_text(doc)


# --- R19: any guide code line is furniture -----------------------------------------------------


def test_clean_strips_any_guide_code_line_whatever_the_detected_code() -> None:
    markdown = (
        "Body one\n"
        "HBS_HRM-WFT- UGD          Page 6 of 21\n"
        "HRM\u2013HBS\u2013ABS\u2013UGD     Page 7 of 21\n"
        "HBS-HRM-PA\u2013UGD\n"
        "_____ HBS-HRM-LBT-\n"
        "HRM-HBS-XYZ-UGD describes the module\n"
        "Body two"
    )
    assert clean_markdown(markdown, "HRM-HBS-OTHER-UGD") == (
        "Body one\nHRM-HBS-XYZ-UGD describes the module\nBody two"
    )
    assert clean_markdown(markdown, None) == clean_markdown(markdown, "HRM-HBS-OTHER-UGD")


def test_doc_code_with_underscore_and_en_dash() -> None:
    def code_of(header: str) -> str | None:
        page = _page(2, "", f"{RULE}\n{RULE}\n{header}   \nbody")
        return doc_code_from_pages(_doc(_page(1), page, page, page))

    assert code_of("HBS_HRM-WFT- UGD") == "HBS_HRM-WFT-"
    assert code_of("HBS-HRM-PA\u2013UGD") == "HBS-HRM-PA\u2013UGD"
    assert code_of("HRM\u2013HBS\u2013ABS-UGD") == "HRM\u2013HBS\u2013ABS-UGD"


# --- R20: leaderless contents ------------------------------------------------------------------

LEADERLESS = (
    "Table of Contents\nOverview \n9 \nAttendance \n10 \n1.1 \nAttendance Architecture \n10 \n"
    "1.2 \nOperational Overview \n11 \n1.2.1 \nPlanning \n11 \n"
)


def test_parse_printed_toc_leaderless() -> None:
    text = f"{CODE}    Page 3 of 9\n{LEADERLESS}Table of Figures\nFigure 1: Flow\n12\n"
    assert parse_printed_toc(_doc(_page(1), _page(2, text=text))) == [
        TocEntry(None, "Overview", 1),
        TocEntry(None, "Attendance", 1),
        TocEntry("1.1", "Attendance Architecture", 2),
        TocEntry("1.2", "Operational Overview", 2),
        TocEntry("1.2.1", "Planning", 3),
    ]


def test_parse_printed_toc_leaderless_over_pages_and_mixed_with_leaders() -> None:
    doc = _doc(
        _page(1),
        _page(2, text=LEADERLESS),
        _page(3, text="1.6 \nSystem Configuration \n26 \n1.6.1 \nSystem Parameters \n26 \n"),
        _page(4, text="1 Overview\nBody text here\nmore text\n"),
    )
    assert parse_printed_toc(doc)[-2:] == [
        TocEntry("1.6", "System Configuration", 2),
        TocEntry("1.6.1", "System Parameters", 3),
    ]
    mixed = (
        "Contents\n1 \nIntroduction ..... 3\nOverview\n9\n2 \nSetup ..... 9\n"
        "Leftover\n3 \nUsers ..... 11\nWrapped title\nsecond line\n12\n"
    )
    assert parse_printed_toc(_doc(_page(1), _page(2, text=mixed))) == [
        TocEntry("1", "Introduction", 1),
        TocEntry(None, "Overview", 1),
        TocEntry("2", "Setup", 1),
        TocEntry("3", "Users", 1),
        TocEntry(None, "Wrapped title second line", 1),
    ]
