"""Tables pasted into tickets: Excel rows (tabs), Markdown rows (pipes), space-aligned columns and
one cell per line under a header block (final review C1). Synthetic values only."""

import pytest

from kb_core.masking import tables
from kb_core.masking.allowlist import Allowlist, file_terms
from kb_core.masking.masker import PiiMasker

pytestmark = pytest.mark.usefixtures("name_analyzer")


def cells(text: str) -> list[tuple[str, str]]:
    """(kind, cell text) for every table span, in text order."""
    return [(s.kind, text[s.start : s.end]) for s in tables.find(text)]


TAB = (
    "Please fix these rows:\n"
    "Emp No\tName\tBasic Salary\tAllowance\tNIC\n"
    "1045\tPradeep Kumara\t85,000.00\t12,500.00\t901234567V\n"
    "1046\tSachini Perera\t92,500\t10000\t912345678V\n"
)
PIPE = (
    "| Emp No | Name | Basic | Net Pay |\n"
    "|---|---|---|---|\n"
    "| 2201 | Jhun Mark Villanueva | 45,000 | 41,250.75 |\n"
    "| 2202 | RHEA MAY OCAMPO | 38000 | 35,100.50 |"
)
LINES = (
    "Hi team, see below.\n"
    "Emp No\nName\nBasic Salary\n"
    "1045\nPradeep Kumara\n85,000.00\n"
    "1046\nSachini Perera\n92500\n"
    "\nThanks"
)
SPACES = (
    "Emp No   Name              Basic Salary   Ticket\n"
    "1045     Pradeep Kumara    85,000.00      77881\n"
    "1046     Sachini Perera    92500          77882"
)


def test_a_tab_separated_table() -> None:
    assert cells(TAB) == [
        ("EMPLOYEE_ID", "1045"),
        ("PERSON", "Pradeep Kumara"),
        ("AMOUNT", "85,000.00"),
        ("AMOUNT", "12,500.00"),
        ("EMPLOYEE_ID", "1046"),
        ("PERSON", "Sachini Perera"),
        ("AMOUNT", "92,500"),
        ("AMOUNT", "10000"),
    ]


def test_a_markdown_table() -> None:
    assert cells(PIPE) == [
        ("EMPLOYEE_ID", "2201"),
        ("PERSON", "Jhun Mark Villanueva"),
        ("AMOUNT", "45,000"),
        ("AMOUNT", "41,250.75"),
        ("EMPLOYEE_ID", "2202"),
        ("PERSON", "RHEA MAY OCAMPO"),
        ("AMOUNT", "38000"),
        ("AMOUNT", "35,100.50"),
    ]


def test_one_cell_per_line_under_a_header_block() -> None:
    assert cells(LINES) == [
        ("EMPLOYEE_ID", "1045"),
        ("PERSON", "Pradeep Kumara"),
        ("AMOUNT", "85,000.00"),
        ("EMPLOYEE_ID", "1046"),
        ("PERSON", "Sachini Perera"),
        ("AMOUNT", "92500"),
    ]


def test_one_cell_per_line_with_the_name_column_first() -> None:
    text = "Name\nEmp No\nBasic\nPradeep Kumara\n1045\n85,000.00\nSachini Perera\n1046\n92500"
    assert cells(text) == [
        ("PERSON", "Pradeep Kumara"),
        ("EMPLOYEE_ID", "1045"),
        ("AMOUNT", "85,000.00"),
        ("PERSON", "Sachini Perera"),
        ("EMPLOYEE_ID", "1046"),
        ("AMOUNT", "92500"),
    ]


def test_space_aligned_columns_and_an_unlabelled_number_column() -> None:
    assert cells(SPACES) == [
        ("EMPLOYEE_ID", "1045"),
        ("PERSON", "Pradeep Kumara"),
        ("AMOUNT", "85,000.00"),
        ("NUMBER", "77881"),
        ("EMPLOYEE_ID", "1046"),
        ("PERSON", "Sachini Perera"),
        ("AMOUNT", "92500"),
        ("NUMBER", "77882"),
    ]


@pytest.mark.parametrize(
    ("header", "value", "kind"),
    [
        ("Employee Code", "1045", "EMPLOYEE_ID"),
        ("Staff ID", "E-1048", "EMPLOYEE_ID"),
        ("EPF No", "12345", "EMPLOYEE_ID"),
        ("Gross Pay", "125000", "AMOUNT"),
        ("Arrears", "1,250", "AMOUNT"),
        ("Remarks", "1,250.50", "AMOUNT"),
        ("Ref", "4567", "NUMBER"),
        ("Date of Birth", "12/05/1990", "DOB"),
        ("Mobile", "077 123 4567", "PHONE"),
    ],
)
def test_a_numeric_cell_takes_its_kind_from_the_header(header: str, value: str, kind: str) -> None:
    text = f"Name\t{header}\nKasun Perera\t{value}\nNimal Silva\t{value}"
    assert (kind, value) in cells(text)


@pytest.mark.parametrize(
    "text",
    [
        "Leave Type\tDays\tFrom\tTo\nAnnual\t3\t2026-10-06\t2026-10-08",  # dates, small counts
        "Shift Name\tStart\tEnd\nMorning Shift\t08:00\t17:00",  # no person column, times
        "Year\tStatus\n2026\tOpen\n2025\tClosed",  # years
        "Module\tScreen\tIssue\nPayroll\tSalary Advance\tBlank page",
    ],
)
def test_product_tables_keep_their_cells(text: str) -> None:
    assert cells(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "The report is blank.\nPlease check it today.\nThanks",
        "Hi Kasun,  the report  is blank.  Thanks.",
        "Emp No\nName\nPlease call me on Monday about the leave.",
        "",
    ],
)
def test_prose_is_not_a_table(text: str) -> None:
    assert cells(text) == []


def test_a_header_that_names_no_person_masks_no_words() -> None:
    text = "Designation\tDepartment\tEmp No\nSenior Executive\tFinance\t1045"
    assert cells(text) == [("EMPLOYEE_ID", "1045")]


def test_the_name_spans_are_layer_four_and_the_numbers_layer_two() -> None:
    layers = {(s.kind, s.layer) for s in tables.find(TAB)}
    assert layers == {("EMPLOYEE_ID", 2), ("AMOUNT", 2), ("PERSON", 4)}


# through the real masker


@pytest.fixture
def table_masker(name_analyzer: object) -> PiiMasker:
    return PiiMasker(Allowlist.from_terms([*file_terms(), "Basic Salary"]))


@pytest.mark.parametrize(
    ("text", "values", "kept"),
    [
        (
            TAB,
            ["1045", "1046", "85,000.00", "12,500.00", "92,500", "10000", "Pradeep", "Kumara",
             "Sachini", "Perera", "901234567V"],
            ["Emp No\tName\tBasic Salary\tAllowance\tNIC"],
        ),
        (
            PIPE,
            ["2201", "2202", "45,000", "41,250.75", "38000", "35,100.50", "Jhun", "Mark",
             "Villanueva", "RHEA", "MAY", "OCAMPO"],
            ["| Emp No | Name | Basic | Net Pay |"],
        ),
        (
            LINES,
            ["1045", "1046", "85,000.00", "92500", "Pradeep", "Kumara", "Sachini", "Perera"],
            ["Emp No\nName\nBasic Salary\n"],
        ),
        (
            SPACES,
            ["1045", "1046", "85,000.00", "92500", "Pradeep", "Kumara", "Sachini", "Perera"],
            ["Emp No   Name              Basic Salary"],
        ),
    ],
    ids=["tab", "pipe", "lines", "spaces"],
)  # fmt: skip
def test_every_cell_of_a_pasted_table_is_masked(
    table_masker: PiiMasker, text: str, values: list[str], kept: list[str]
) -> None:
    out = table_masker.mask(text).text
    assert [v for v in values if v in out] == []
    assert [k for k in kept if k not in out] == []


@pytest.mark.parametrize(
    ("text", "values", "kept"),
    [
        ("Basic Salary\n85,000\nAllowance\n12,500", ["85,000", "12,500"],
         ["Basic Salary", "Allowance"]),
        ("Salary\n125,000\n", ["125,000"], ["Salary\n"]),
        ("Hi team,\nMy details:\nBasic Salary\n85000\nPlease correct it.", ["85000"],
         ["Basic Salary\n"]),
        ("Gross Salary\nRs 95,000\nNet Salary\n88000", ["95,000", "88000"],
         ["Gross Salary\n", "Net Salary\n"]),
        ("Emp No\n1045\nBasic Salary\n85000", ["1045", "85000"], ["Emp No\n", "Basic Salary\n"]),
        ("Basic Salary -\n85,000", ["85,000"], ["Basic Salary -\n"]),
        ("Basic Salary:\n\n85,000", ["85,000"], ["Basic Salary:\n"]),
        ("The basic salary is\n85,000 per month", ["85,000"], ["The basic salary is\n"]),
        ("Net pay for March\n85,000", ["85,000"], ["Net pay for March\n"]),
        ("Salary was changed\nfrom 85000 to 80000", ["85000", "80000"], ["Salary was changed\n"]),
        ("Tel\n712 3456", ["712 3456"], ["Tel\n"]),
    ],
)  # fmt: skip
def test_a_value_on_the_line_under_its_label_is_masked_and_the_label_stays(
    table_masker: PiiMasker, text: str, values: list[str], kept: list[str]
) -> None:
    out = table_masker.mask(text).text
    assert [v for v in values if v in out] == []
    assert [k for k in kept if k not in out] == []


@pytest.mark.parametrize("text", [LINES, TAB.replace("\tNIC", "").replace("\t901234567V", "")])
def test_in_a_pasted_table_the_header_decides_the_kind_of_a_cell(
    table_masker: PiiMasker, text: str
) -> None:
    # "Basic Salary" stands right above "1045" (or ends the header row); the column says Emp No
    s = table_masker.session()
    s.mask(text)
    kinds = {value: placeholder.split("_")[0] for placeholder, value in s.mapping.items()}
    assert kinds["1045"] == "<EMPLOYEE"


def test_the_leak_check_finds_the_numbers_of_a_table_in_a_draft(table_masker: PiiMasker) -> None:
    s = table_masker.session()
    leaks = s.find_leaks("| Emp No | Basic |\n|---|---|\n| 1001 | 50,000 |")
    assert sorted(leak.kind for leak in leaks) == ["AMOUNT", "EMPLOYEE_ID"]


def test_a_short_last_row_does_not_swallow_the_next_table() -> None:
    one = "Emp No\nName\nBasic\n2047\nNilmini Herath\n92500\nRs 85,000\n"
    text = one + "\n" + one
    found = [(kind, value) for kind, value in cells(text) if value in ("2047", "92500")]
    assert found == [("EMPLOYEE_ID", "2047"), ("AMOUNT", "92500")] * 2
