"""Tables pasted into tickets: Excel rows (tabs), Markdown rows (pipes), space-aligned columns and
one cell per line under a header block (final review C1). Synthetic values only."""

import time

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
    # a ticket number under its own header says nothing about a person (final re-review NB-3)
    assert cells(SPACES) == [
        ("EMPLOYEE_ID", "1045"),
        ("PERSON", "Pradeep Kumara"),
        ("AMOUNT", "85,000.00"),
        ("EMPLOYEE_ID", "1046"),
        ("PERSON", "Sachini Perera"),
        ("AMOUNT", "92500"),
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


# product tables keep their meaning (final re-review NB-3): leave balances, hours, codes,
# versions, times, a "Name" column of places and leave types


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Leave Type\tEntitled\tTaken\tBalance\nAnnual\t14.0\t3.5\t10.5\nCasual\t7.00\t2.00\t5.00",
         ["14.0", "3.5", "10.5", "7.00", "2.00", "5.00"]),
        ("Leave Type\tDays\tBalance Days\nAnnual\t14.5\t10.5\nMedical\t21.0\t21.0",
         ["14.5", "10.5", "21.0"]),
        ("| Leave Type | Entitlement | Utilised | Balance |\n|---|---|---|---|\n"
         "| Annual | 14.00 | 4.50 | 9.50 |", ["14.00", "4.50", "9.50"]),
        ("Date\tOT Hours\n2026-10-01\t12.50\n2026-10-02\t3.75", ["12.50", "3.75"]),
        ("Employee\tTotal Hours\nKasun Perera\t160.5", ["160.5"]),
        ("Name\tCode\nHead Office\tHO01\nColombo Branch\tCB02\nAnnual Leave\tAL",
         ["Head Office", "Colombo Branch", "Annual Leave"]),
        ("Name\tDays\nAnnual Leave\t14\nCasual Leave\t7\nMedical Leave\t21",
         ["Annual Leave", "Casual Leave", "Medical Leave"]),
        ("Code\tMessage\n500\tInternal Server Error\n404\tPage Not Found\n401\tUnauthorized",
         ["500", "404", "401"]),
        ("Module\tVersion\tBuild\nLeave\t10.2.15.3\t2026\nPayroll\t4.12.100\t1987",
         ["10.2.15.3", "4.12.100", "1987"]),
        ("2026-10-06\t10:15\tERROR\t500\tLeaveService timeout after 3000 ms", ["500"]),
        ("Shift Name\tStart\tEnd\nDay Shift\t0800\t1700\nNight Shift\t2000\t0500",
         ["0800", "1700", "2000", "0500"]),
        ("Item\tQty\tUnit Price\nLaptop\t120\t250000", ["120"]),
        ("Year\tLeave\n2025\t14\n2026\t21", ["2025", "2026"]),
        ("Server\tIP\nApp\t192.168.100.200\nDB\t10.0.0.15", ["192.168.100.200", "10.0.0.15"]),
        ("Steps\nPayroll\nEmployee\nSalary Details\nBasic Salary\n2026\nClick Edit\nSave",
         ["Salary Details", "Basic Salary", "2026", "Click Edit", "Save"]),
    ],
)  # fmt: skip
def test_product_values_in_a_table_stay(text: str, kept: list[str]) -> None:
    found = [value for _, value in cells(text)]
    assert [k for k in kept if any(k in value for value in found)] == []


def test_a_balance_header_with_a_pay_word_still_holds_amounts() -> None:
    assert cells("Name\tLoan Balance\nKasun Perera\t125,000") == [
        ("PERSON", "Kasun Perera"),
        ("AMOUNT", "125,000"),
    ]


def test_a_person_header_still_types_names_that_look_like_words() -> None:
    assert cells("Employee Name\tDays\nMark Bautista\t14") == [("PERSON", "Mark Bautista")]


@pytest.mark.parametrize("header", ["ID", "No", "No.", "#", "Code"])
def test_a_bare_id_column_next_to_a_name_column_holds_employee_numbers(header: str) -> None:
    text = f"{header}\tName\tBasic\n1045\tKasun Perera\t85000\n1046\tNimal Silva\t92500"
    found = cells(text)
    assert ("EMPLOYEE_ID", "1045") in found and ("EMPLOYEE_ID", "1046") in found
    stacked = f"{header}\nName\nBasic\n1045\nKasun Perera\n85000"
    assert ("EMPLOYEE_ID", "1045") in cells(stacked)


def test_a_headerless_table_masks_its_longer_numbers_not_three_digit_codes() -> None:
    text = "1045\tPradeep Kumarasiri\t85000\n1046\tNadeesha Liyanage\t72000\n500\tFailed\t404"
    assert [v for k, v in cells(text) if k != "PERSON"] == ["1045", "85000", "1046", "72000"]


@pytest.mark.parametrize(
    "text",
    [
        "Employee Name\tKasun Wickramage\nBasic Salary\t85,000",
        "Employee Name\tKasun Wickramage\nEmp No\t1045\nBasic Salary\t85,000\n",
    ],
)
def test_two_columns_of_labels_and_values_are_read_row_by_row(text: str) -> None:
    found = cells(text)
    assert ("PERSON", "Kasun Wickramage") in found and ("AMOUNT", "85,000") in found
    assert not any(value in ("Basic Salary", "Emp No") for _, value in found)
    if "1045" in text:
        assert ("EMPLOYEE_ID", "1045") in found


def test_many_short_header_like_lines_are_scanned_in_linear_time() -> None:
    words = ["Leave", "Apply", "Employee", "Salary", "Name", "Manager", "Click Save", "Payroll"]
    text = "\n".join(words[(i * 7 + i // 3) % len(words)] for i in range(8000))
    start = time.process_time()  # CPU time: a busy machine must not fail the test
    tables.find(text)
    assert time.process_time() - start < 2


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


# fresh final review of the second fix round: a header row over a total row (I-2), year-like
# amounts (I-3), grouped amounts and "... No" columns under other headers (I-6)


@pytest.mark.parametrize(
    ("text", "amounts"),
    [
        ("Name\tAmount\nKasun Perera\t85,000\nNimal Silva\t90,000\nTotal Salary\t175,000",
         ["85,000", "90,000"]),
        ("Employee Name\tNet Pay\nKasun Perera\t85,000\nNimal Silva\t90,000\n"
         "Total Net Pay\t175,000", ["85,000", "90,000"]),
        ("Name\tSalary\nKasun Perera\t85000\nNimal Silva\t92000\nNet Pay\t177000",
         ["85000", "92000"]),
    ],
)  # fmt: skip
def test_a_header_row_over_a_total_row_is_still_a_header(text: str, amounts: list[str]) -> None:
    found = cells(text)
    assert [a for a in amounts if ("AMOUNT", a) not in found] == []


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("Name\tBasic Salary\nKasun Perera\t2050\nNimal Silva\t1980",
         [("AMOUNT", "2050"), ("AMOUNT", "1980")]),
        ("Emp No\tName\tAllowance\n1045\tKasun Perera\t2000\n1046\tNimal Silva\t2500",
         [("AMOUNT", "2000"), ("EMPLOYEE_ID", "1046")]),
        ("Emp No\nName\nBasic Salary\n1045\nKasun Perera\n85000\n1046\nNimal Silva\n2000\n"
         "1047\nRuwan Dias\n90000",
         [("AMOUNT", "2000"), ("EMPLOYEE_ID", "1047"), ("AMOUNT", "90000")]),
    ],
)  # fmt: skip
def test_a_year_like_value_under_a_pay_or_employee_header_is_masked(
    text: str, values: list[tuple[str, str]]
) -> None:
    found = cells(text)
    assert [v for v in values if v not in found] == []


@pytest.mark.parametrize(
    ("header", "value", "kind"),
    [
        ("Remuneration", "85,000", "AMOUNT"),
        ("Leave Encashment", "25,000", "AMOUNT"),
        ("Outstanding Balance", "125,000", "AMOUNT"),
        ("Payroll No", "10452", "EMPLOYEE_ID"),
        ("Badge No", "3345", "EMPLOYEE_ID"),
    ],
)
def test_grouped_amounts_and_numbers_next_to_a_name_column_are_masked(
    header: str, value: str, kind: str
) -> None:
    assert (kind, value) in cells(f"Name\t{header}\nKasun Perera\t{value}\nNimal Silva\t{value}")


@pytest.mark.parametrize(
    "text",
    [
        "Name\tTotal Hours\nKasun Perera\t1,250\nNimal Silva\t1,100",
        "Name\tTicket No\tIssue\nKasun Perera\t40521\tBlank page",
    ],
)
def test_unit_columns_and_ticket_numbers_stay(text: str) -> None:
    assert [kind for kind, _ in cells(text) if kind != "PERSON"] == []
