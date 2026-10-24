"""Search eval harness: how well does the guide search rank the sections a reviewer expects?

Pure logic, no database and no AI calls: `run_eval` takes the search as a function, so the tests
use a stub and `run.py` plugs in the real one. A saved run holds only case numbers, ranks and
section labels, never the question text (the questions may come from real tickets).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

DEFAULT_K = 5


@dataclass(frozen=True)
class EvalCase:
    question: str
    expected: tuple[str, ...]
    company_id: int | None = None


@dataclass(frozen=True)
class CaseResult:
    number: int  # 1-based position of the case in the questions file
    rank: int | None  # 1-based rank of the first correct section; None when not in the top k
    labels: tuple[str, ...]  # the section labels the search returned, best first


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _expected(value: Any) -> tuple[str, ...]:
    items = value if isinstance(value, list) else [value]
    return tuple(text for item in items if (text := _text(item)))


def _case(number: int, raw: Any) -> EvalCase:
    if not isinstance(raw, dict):
        raise ValueError(f"case {number}: expected a mapping with 'question' and 'expected'")
    question = _text(raw.get("question"))
    if not question:
        raise ValueError(f"case {number}: 'question' is missing or empty")
    expected = _expected(raw.get("expected"))
    if not expected:
        raise ValueError(f"case {number}: 'expected' is missing or empty")
    company_id = raw.get("company_id")
    if company_id is not None and (not isinstance(company_id, int) or isinstance(company_id, bool)):
        raise ValueError(f"case {number}: 'company_id' must be a whole number")
    return EvalCase(question, expected, company_id)


def load_cases(path: Path) -> list[EvalCase]:
    """Read a YAML list of `{question, expected: str | list[str], company_id?}`."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path.name}: expected a list of cases")
    return [_case(number, raw) for number, raw in enumerate(data, start=1)]


def first_correct_rank(labels: Sequence[str], expected: Sequence[str]) -> int | None:
    """1-based rank of the first label that contains one of the expected strings (casefolded)."""
    wanted = [text.casefold() for text in expected if text]
    for rank, label in enumerate(labels, start=1):
        folded = label.casefold()
        if any(text in folded for text in wanted):
            return rank
    return None


def run_eval(
    cases: Sequence[EvalCase],
    search: Callable[[str, int | None], list[str]],
    k: int = DEFAULT_K,
) -> list[CaseResult]:
    """Run each question through `search` (section labels, best first); score the top k."""
    results = []
    for number, case in enumerate(cases, start=1):
        labels = tuple(search(case.question, case.company_id)[:k])
        results.append(CaseResult(number, first_correct_rank(labels, case.expected), labels))
    return results


def summarise(results: Sequence[CaseResult], k: int = DEFAULT_K) -> dict[str, Any]:
    """Recall@k, the mean first-correct rank (found cases only) and the mean reciprocal rank."""
    ranks = [r.rank for r in results if r.rank is not None]
    total = len(results)
    return {
        "cases": total,
        "found": len(ranks),
        "recall_at_k": len(ranks) / total if total else 0.0,
        "mean_first_correct_rank": sum(ranks) / len(ranks) if ranks else None,
        "mrr": sum(1 / rank for rank in ranks) / total if total else 0.0,
        "k": k,
    }


def save_run(
    results: Sequence[CaseResult],
    summary: dict[str, Any],
    out_dir: Path,
    meta: dict[str, Any],
) -> Path:
    """Write the run to `<out_dir>/<UTC timestamp>.json`: meta, summary and per-case ranks."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    cases = [{"number": r.number, "rank": r.rank, "labels": list(r.labels)} for r in results]
    body = {"meta": meta, "summary": summary, "cases": cases}
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
