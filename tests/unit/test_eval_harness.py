"""The search eval harness: matching, scoring, loading questions and saving runs (all data
synthetic; the search is a stub, so nothing touches the database or the AI service)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.eval.harness import (
    CaseResult,
    EvalCase,
    first_correct_rank,
    load_cases,
    run_eval,
    save_run,
    summarise,
)

EXAMPLE_FILE = Path(__file__).parents[1] / "eval" / "questions.example.yaml"


def test_first_correct_rank_matches_case_insensitive_substrings() -> None:
    labels = ["Payroll > Payslip", "Absence > Leave > Leave Entitlement"]
    assert first_correct_rank(labels, ["leave entitlement"]) == 2
    assert first_correct_rank(labels, ["Roster"]) is None


def test_first_correct_rank_takes_the_earliest_of_several_expected() -> None:
    labels = ["A > One", "B > Two", "C > Three"]
    assert first_correct_rank(labels, ["three", "two"]) == 2


def test_summary_counts_recall_and_ranks() -> None:
    results = [CaseResult(1, 1, ()), CaseResult(2, 3, ()), CaseResult(3, None, ())]
    s = summarise(results, k=5)
    assert s["cases"] == 3 and s["found"] == 2 and s["k"] == 5
    assert s["recall_at_k"] == pytest.approx(2 / 3) and s["mean_first_correct_rank"] == 2.0
    assert s["mrr"] == pytest.approx((1 + 1 / 3 + 0) / 3)


def test_summary_of_nothing_found_has_no_mean_rank() -> None:
    s = summarise([CaseResult(1, None, ())], k=5)
    assert s["found"] == 0 and s["recall_at_k"] == 0 and s["mrr"] == 0
    assert s["mean_first_correct_rank"] is None


def test_summary_of_no_cases_does_not_divide_by_zero() -> None:
    s = summarise([], k=5)
    assert s["cases"] == 0 and s["recall_at_k"] == 0 and s["mean_first_correct_rank"] is None


def test_run_eval_uses_the_search_and_cuts_at_k() -> None:
    cases = [EvalCase("q1", ("b",)), EvalCase("q2", ("z",), company_id=7)]
    calls: list[tuple[str, int | None]] = []

    def search(q: str, c: int | None) -> list[str]:
        calls.append((q, c))
        return ["a", "b", "c", "d", "e", "f"]

    results = run_eval(cases, search, k=5)
    assert [r.rank for r in results] == [2, None] and calls[1] == ("q2", 7)
    assert [r.number for r in results] == [1, 2]
    assert all(len(r.labels) == 5 for r in results)


def test_run_eval_ignores_a_correct_label_past_k() -> None:
    results = run_eval([EvalCase("q", ("f",))], lambda q, c: ["a", "b", "c", "d", "e", "f"], k=5)
    assert results[0].rank is None


def test_load_cases_reads_yaml_and_names_a_bad_case(tmp_path: Path) -> None:
    good = tmp_path / "good.yaml"
    good.write_text(
        "- question: How do I see my leave balance?\n"
        "  expected: Leave Entitlement\n"
        "- question: Payslip shows the wrong tax\n"
        "  expected: [Payslip, Tax]\n"
        "  company_id: 42\n",
        encoding="utf-8",
    )
    cases = load_cases(good)
    assert cases == [
        EvalCase("How do I see my leave balance?", ("Leave Entitlement",), None),
        EvalCase("Payslip shows the wrong tax", ("Payslip", "Tax"), 42),
    ]

    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "- question: Fine question\n  expected: Something\n- question: No expected here\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="case 2"):
        load_cases(bad)


@pytest.mark.parametrize(
    "text",
    [
        "- expected: x\n",
        "- question: '  '\n  expected: x\n",
        "- question: q\n  expected: []\n",
        "- question: q\n  expected: ''\n",
        "- question: q\n  expected: ['']\n",
    ],
)
def test_load_cases_rejects_missing_or_empty_fields(tmp_path: Path, text: str) -> None:
    path = tmp_path / "q.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="case 1"):
        load_cases(path)


def test_load_cases_rejects_a_file_that_is_not_a_list(tmp_path: Path) -> None:
    path = tmp_path / "q.yaml"
    path.write_text("question: q\nexpected: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="list"):
        load_cases(path)


def test_saved_run_holds_no_question_text(tmp_path: Path) -> None:
    results = run_eval([EvalCase("secret question", ("b",))], lambda q, c: ["b"])
    summary = summarise(results)
    path = save_run(results, summary, tmp_path, {"model": "m"})
    text = path.read_text(encoding="utf-8")
    assert "secret question" not in text
    saved = json.loads(text)
    assert saved["cases"][0]["rank"] == 1 and saved["cases"][0]["number"] == 1
    assert saved["cases"][0]["labels"] == ["b"]
    assert saved["meta"] == {"model": "m"} and saved["summary"]["found"] == 1
    assert path.parent == tmp_path and path.suffix == ".json"
    assert len(path.stem) == len("20261014T093000Z") and path.stem.endswith("Z")


def test_save_run_creates_the_output_folder(tmp_path: Path) -> None:
    out = tmp_path / "data" / "eval" / "runs"
    path = save_run([], summarise([]), out, {})
    assert path.exists() and path.parent == out


def test_example_questions_file_loads() -> None:
    assert len(load_cases(EXAMPLE_FILE)) >= 3
