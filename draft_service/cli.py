"""Command line of the draft service."""

from __future__ import annotations

import typer

from kb_core.service import not_implemented

app = typer.Typer(help="Draft service (WeKnora)", no_args_is_help=True)


@app.command()
def draft(ticket_id: int) -> None:
    """Draft a reply for one ticket."""
    not_implemented("draft", "V2 phase 1")


if __name__ == "__main__":
    app()
