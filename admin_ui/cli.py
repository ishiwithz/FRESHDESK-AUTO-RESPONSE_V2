"""Admin UI CLI."""

from __future__ import annotations

import typer

from kb_core.service import not_implemented

app = typer.Typer(help="Guide admin UI.", no_args_is_help=True)


@app.command()
def serve() -> None:
    """Run the admin web app."""
    not_implemented("serve", "Phase 2b")


@app.command("reset-admin-password")
def reset_admin_password() -> None:
    """Reset the Admin password."""
    not_implemented("reset-admin-password", "Phase 2b")
