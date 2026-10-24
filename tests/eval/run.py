"""Run the search eval on the real guides: `uv run python -m tests.eval.run`.

Each question is masked and embedded by `kb_core.search.search` (one embedding call per question)
and the guide sections it returns are compared with the expected ones. Nothing is written to
Freshdesk. The run is saved under `data/eval/runs/` as ranks and section labels only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from kb_core.ai import get_ai_client
from kb_core.config import get_settings
from kb_core.db import connect
from kb_core.search import search
from reply_assistant.drafting import section_label
from tests.eval.harness import CaseResult, load_cases, run_eval, save_run, summarise

EXAMPLE_FILE = "tests/eval/questions.example.yaml"
DEFAULT_QUESTIONS = Path("data/eval/questions.yaml")
DEFAULT_OUT = Path("data/eval/runs")

app = typer.Typer(add_completion=False, help="Search eval: recall@k and first-correct rank.")


def case_line(result: CaseResult, k: int) -> str:
    if result.rank is None:
        return f"#{result.number} not in top {k}"
    return f"#{result.number} rank {result.rank}"


def summary_lines(summary: dict[str, Any]) -> list[str]:
    mean = summary["mean_first_correct_rank"]
    return [
        f"cases {summary['cases']}, found {summary['found']} in the top {summary['k']}",
        f"recall@{summary['k']} {summary['recall_at_k']:.2f}",
        f"mean first-correct rank {'-' if mean is None else f'{mean:.2f}'}",
        f"mrr {summary['mrr']:.3f}",
    ]


@app.command()
def main(
    questions: Annotated[Path, typer.Option(help="YAML file of questions.")] = DEFAULT_QUESTIONS,
    k: Annotated[int, typer.Option(min=1, help="Sections to look at per question.")] = 5,
    out: Annotated[Path, typer.Option(help="Folder for the saved run.")] = DEFAULT_OUT,
) -> None:
    if not questions.is_file():
        typer.echo(
            f"Questions file not found: {questions}. Copy {EXAMPLE_FILE} to "
            f"{DEFAULT_QUESTIONS} and fill it in (the data/eval/ folder is git-ignored).",
            err=True,
        )
        raise typer.Exit(2)
    try:
        cases = load_cases(questions)
    except ValueError as exc:
        typer.echo(f"{questions}: {exc}", err=True)
        raise typer.Exit(2) from None

    settings = get_settings()
    ai = get_ai_client(settings)
    with connect(settings.database_url, autocommit=True) as conn:

        def search_labels(question: str, company_id: int | None) -> list[str]:
            result = search(
                question,
                company_id,
                None,
                k_guides=k,
                k_tickets=0,
                conn=conn,
                ai=ai,
                settings=settings,
            )
            return [section_label(hit) for hit in result.guides]

        results = run_eval(cases, search_labels, k=k)

    summary = summarise(results, k=k)
    for result in results:
        typer.echo(case_line(result, k))
    for line in summary_lines(summary):
        typer.echo(line)
    meta = {
        "embedding_model": settings.embedding_model,
        "questions_file": questions.name,
        "k": k,
    }
    typer.echo(f"saved {save_run(results, summary, out, meta)}")


if __name__ == "__main__":
    app()
