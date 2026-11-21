"""Command line of the draft service."""

from __future__ import annotations

import typer
import uvicorn

from draft_service.freshdesk import FreshdeskClient
from draft_service.web import HOST, Services, create_app
from draft_service.weknora import WeKnoraClient
from kb_core.config import MissingSettingError, Settings, get_settings
from kb_core.logs import configure_logging
from kb_core.masking import get_masker

app = typer.Typer(help="Draft service (WeKnora)", no_args_is_help=True)


def build_services(settings: Settings) -> Services:
    """The real Freshdesk and WeKnora clients; a missing `.env` value is reported by name."""
    return Services(
        freshdesk=FreshdeskClient(settings),
        agent=WeKnoraClient(settings),
        masker=lambda: get_masker(settings=settings),
        lookback_days=settings.draft_lookback_days,
        tz=settings.tz,
        automation_agents=settings.automation_agents,
    )


@app.callback()
def main() -> None:
    """Draft service (WeKnora)."""


@app.command()
def serve(
    port: int | None = typer.Option(None, help="Port on 127.0.0.1 (default: UI_PORT from .env)."),
    host: str = typer.Option(
        HOST,
        help="Address to bind. Only the Docker image uses 0.0.0.0, and Compose publishes the "
        "port on 127.0.0.1 of the machine (decision 19).",
    ),
) -> None:
    """Start the operator page: load tickets, draft with WeKnora, send private notes."""
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        services = build_services(settings)
    except MissingSettingError as exc:
        typer.echo(f"serve: {exc} (see .env.example)", err=True)
        raise typer.Exit(1) from exc
    port = port or settings.ui_port
    typer.echo(f"Operator page: http://{HOST}:{port}  (this machine only; Ctrl+C to stop)")
    uvicorn.run(create_app(services), host=host, port=port, log_config=None, access_log=False)


if __name__ == "__main__":
    app()
