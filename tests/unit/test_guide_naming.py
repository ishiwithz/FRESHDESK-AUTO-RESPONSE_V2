import re
from pathlib import Path

import pytest

from guide_ingestor.naming import (
    DuplicateGuideError,
    discover_guides,
    list_guide_paths,
    module_name_for,
    parse_guide_file,
)
from kb_core.config import Settings

PATTERN = re.compile(str(Settings.model_fields["guide_file_pattern"].default))
GUIDES = Path("guides")

# (folder, file name, module code, country, module name) for the 50 real guides; names only.
REAL_GUIDES = [
    ("Absence Management", "HBS-HRM-ABS-UGD.pdf", "ABS", None, "Absence Management"),
    ("Audit Manager", "HBS-HRM-AMM-UGD.pdf", "AMM", None, "Audit Manager"),
    ("Benefit Management", "HBS-HRM-BMM-UGD.pdf", "BMM", None, "Benefit Management"),
    ("Canteen Management System", "HBS-HRM-CMS-UGD.pdf", "CMS", None, "Canteen Management System"),
    ("Chatbot (Lexi)", "HBS-HRM-LEXI-UGD.pdf", "LEXI", None, "Chatbot (Lexi)"),
    ("Common Components", "HBS-HRM-COMC-UGD.pdf", "COMC", None, "Common Components"),
    ("Common Configurator", "HBS-HRM-CCT-UGD.pdf", "CCT", None, "Common Configurator"),
    ("Data Import", "HBS-HRM-DIT-UGD.pdf", "DIT", None, "Data Import"),
    ("Digital Signature", "HBS-HRM-DGS-UGD.pdf", "DGS", None, "Digital Signature"),
    ("Disciplinary Management", "HBS-HRM-DMM-UGD.pdf", "DMM", None, "Disciplinary Management"),
    ("Dynamic Data Structures", "HBS-HRM-DDS-UGD.pdf", "DDS", None, "Dynamic Data Structures"),
    ("Eligibility Configurator", "HBS-HRM-ECT-UGD.pdf", "ECT", None, "Eligibility Configurator"),
    (
        "Employee Information Manager - Philippines",
        "HBS-HRM-EIM-PHIL-UGD.pdf",
        "EIM",
        "PHIL",
        "Employee Information Manager",
    ),
    (
        "Employee Information Manager",
        "HBS-HRM-EIM-UGD.pdf",
        "EIM",
        None,
        "Employee Information Manager",
    ),
    ("Employee Life Cycle", "HBS-HRM-ELC-UGD.pdf", "ELC", None, "Employee Life Cycle"),
    (
        "Enterprise Security Manager",
        "HBS-HRM-ESM-UGD.pdf",
        "ESM",
        None,
        "Enterprise Security Manager",
    ),
    ("Formula Builder", "HBS-HRM-FBT-UGD.pdf", "FBT", None, "Formula Builder"),
    ("Grievance Handling", "HBS-HRM-GHM-UGD.pdf", "GHM", None, "Grievance Handling"),
    ("Job Scheduler", "HBS-HRM-JSD-UGD.pdf", "JSD", None, "Job Scheduler"),
    ("Label Configurator", "HBS-HRM-LBT-UGD.pdf", "LBT", None, "Label Configurator"),
    ("Loan", "HBS-HRM-LNM-UGD.pdf", "LNM", None, "Loan"),
    ("Low Code Solution", "HBS-HRM-LCNC-UGD.pdf", "LCNC", None, "Low Code Solution"),
    ("Mobile App", "HRM-HBS-MobileApp-QuickGuide.pdf", "MOBILEAPP", None, "Mobile App"),
    ("Offboarding", "HBS-HRM-OFB-UGD.pdf", "OFB", None, "Offboarding"),
    (
        "On Demand Reports (Ad Hoc Reporting)",
        "HBS-HRM-ADR-UGD.pdf",
        "ADR",
        None,
        "On Demand Reports (Ad Hoc Reporting)",
    ),
    ("Onboarding", "HBS-HRM-ONB-UGD.pdf", "ONB", None, "Onboarding"),
    ("Organizational Chart", "HBS-HRM-OCT-UGD.pdf", "OCT", None, "Organizational Chart"),
    ("Payroll - Indonesia", "HBS-HRM-PAY-IDN-UGD.pdf", "PAY", "IDN", "Payroll"),
    ("Payroll - Philippines", "HBS-HRM-PAY-PHIL\u2013UGD.pdf", "PAY", "PHIL", "Payroll"),
    ("Payroll - Sri Lanka", "HBS-HRM-PAY-SL\u2013UGD.pdf", "PAY", "SL", "Payroll"),
    ("Payroll", "HBS-HRM-PAY-UGD.pdf", "PAY", None, "Payroll"),
    (
        "Performance (360 Degree Feedback)",
        "HRM-HBS-PRF(360 Degree Feedback)-UGD.pdf",
        "PRF",
        None,
        "Performance (360 Degree Feedback)",
    ),
    ("Performance", "HBS-HRM-PRF-UGD.pdf", "PRF", None, "Performance"),
    ("Predictive Analytics", "HBS-HRM-PA-UGD.pdf", "PA", None, "Predictive Analytics"),
    ("Probation Evaluation", "HBS-HRM-PRE-UGD.pdf", "PRE", None, "Probation Evaluation"),
    ("Recruitment", "HBS-HRM-REC-UGD.pdf", "REC", None, "Recruitment"),
    ("Report Navigator", "HBS-HRM-RNT-UGD.pdf", "RNT", None, "Report Navigator"),
    ("Report Scheduler", "HBS-HRM-RSL-UGD.pdf", "RSL", None, "Report Scheduler"),
    ("Request Tracker", "HBS-HRM-RTM-UGD.pdf", "RTM", None, "Request Tracker"),
    (
        "Self Service Human Resources - Philippines",
        "HBS-HRM-SSHR-PHIL-UGD.pdf",
        "SSHR",
        "PHIL",
        "Self Service Human Resources",
    ),
    (
        "Self Service Human Resources - Widgets",
        "HBS-HRM-SHR-UGD(Widgets).pdf",
        "SHR",
        None,
        "Self Service Human Resources - Widgets",
    ),
    (
        "Self-Service Human Resource",
        "HBS-HRM-SSHR-UGD.pdf",
        "SSHR",
        None,
        "Self-Service Human Resource",
    ),
    ("Survey Tool", "HBS-HRM-SURVEYTOOL-UGD.pdf", "SURVEYTOOL", None, "Survey Tool"),
    ("Template Designer", "HBS-HRM-TDN-UGD.pdf", "TDN", None, "Template Designer"),
    (
        "Time & Attendance - Philippines",
        "HBS-HRM-TNA-PHIL-UGD.pdf",
        "TNA",
        "PHIL",
        "Time & Attendance",
    ),
    ("Time & Attendance", "HBS-HRM-TNA-UGD.pdf", "TNA", None, "Time & Attendance"),
    ("Timesheet", "HBS-HRM-TSM-UGD.pdf", "TSM", None, "Timesheet"),
    ("Training and Development", "HBS-HRM-TND-UGD.pdf", "TND", None, "Training and Development"),
    ("Workflow", "HBS-HRM-WFT-UGD.pdf", "WFT", None, "Workflow"),
    ("Workforce Planning", "HBS-HRM-WFP-UGD.pdf", "WFP", None, "Workforce Planning"),
]


@pytest.mark.parametrize(("folder", "file_name", "code", "country", "name"), REAL_GUIDES)
def test_real_guide_names(
    folder: str, file_name: str, code: str, country: str | None, name: str
) -> None:
    guide = parse_guide_file(GUIDES / folder / file_name, GUIDES, PATTERN)
    assert guide is not None
    assert (guide.module_code, guide.country, guide.module_name) == (code, country, name)
    assert (guide.source_id, guide.folder) == (file_name, folder)


def test_real_guide_list_has_50_unique_file_names() -> None:
    assert len(REAL_GUIDES) == 50
    assert len({row[1] for row in REAL_GUIDES}) == 50


def test_unmatched_name_returns_none() -> None:
    assert parse_guide_file(GUIDES / "A" / "Brochure.pdf", GUIDES, PATTERN) is None


def test_pdf_directly_in_guides_dir_uses_module_code_as_name() -> None:
    guide = parse_guide_file(GUIDES / "HBS-HRM-ABS-UGD.pdf", GUIDES, PATTERN)
    assert guide is not None
    assert (guide.module_code, guide.module_name, guide.folder) == ("ABS", "ABS", "")


def test_module_name_for() -> None:
    assert module_name_for("Payroll - Sri Lanka", "SL") == "Payroll"
    assert module_name_for("Payroll - Sri Lanka", None) == "Payroll - Sri Lanka"
    assert module_name_for("Payroll", "SL") == "Payroll"


def _touch(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF")
    return path


def test_list_skips_deeper_and_removed_folders(tmp_path: Path) -> None:
    root_pdf = _touch(tmp_path, "root.pdf")
    upper = _touch(tmp_path, "X.PDF")
    nested = _touch(tmp_path, "A", "x.pdf")
    _touch(tmp_path, "A", "B", "deep.pdf")
    _touch(tmp_path, "_removed", "old.pdf")
    _touch(tmp_path, ".hidden", "h.pdf")
    _touch(tmp_path, "A", "notes.txt")
    assert list_guide_paths(tmp_path) == sorted([root_pdf, upper, nested])


def test_duplicate_file_names_raise(tmp_path: Path) -> None:
    first = _touch(tmp_path, "A", "HBS-HRM-ABS-UGD.pdf")
    second = _touch(tmp_path, "B", "HBS-HRM-ABS-UGD.pdf")
    with pytest.raises(DuplicateGuideError) as exc:
        discover_guides(tmp_path, PATTERN)
    assert str(first) in str(exc.value)
    assert str(second) in str(exc.value)


def test_discover_splits_guides_and_unmatched(tmp_path: Path) -> None:
    _touch(tmp_path, "Absence", "HBS-HRM-ABS-UGD.pdf")
    brochure = _touch(tmp_path, "Absence", "Brochure.pdf")
    guides, unmatched = discover_guides(tmp_path, PATTERN)
    assert [g.source_id for g in guides] == ["HBS-HRM-ABS-UGD.pdf"]
    assert unmatched == [brochure]
