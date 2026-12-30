"""Unified command-line interface for Melies (`melies serve`, `melies tui`, `melies eval`)."""

from __future__ import annotations

import os
from typing import Annotated

import typer
import uvicorn

from melies import __version__
from melies.config.models import ModelRouter
from melies.config.settings import DataMode, MeliesSettings, get_settings
from melies.observability.logging import configure_logging, get_logger

cli = typer.Typer(
    name="melies",
    help="Melies — Paris cinema concierge multi-agent system.",
    no_args_is_help=True,
)


@cli.command()
def version() -> None:
    """Display Melies version and active 3-tier Gemini model routing table."""
    settings = get_settings()
    configure_logging(settings)
    router = ModelRouter(settings)
    typer.echo(f"melies {__version__} (mode={settings.data_mode.value})")
    for role, info in router.routing_table().items():
        typer.echo(f"  {role}: [{info['tier']}] {info['model']}")


@cli.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind host for the FastAPI server.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Bind port for the FastAPI server.")] = 8080,
    mode: Annotated[
        DataMode | None,
        typer.Option(help="Override MELIES_DATA_MODE (hybrid|live|fixture)."),
    ] = None,
) -> None:
    """Start the unified FastAPI + Web UI + ADK Runner server."""
    if mode is not None:
        os.environ["MELIES_DATA_MODE"] = mode.value
    get_settings.cache_clear()
    settings = get_settings()
    configure_logging(settings)
    get_logger("melies.cli").info(
        "cli.serve.starting",
        host=host,
        port=port,
        data_mode=settings.data_mode.value,
    )
    uvicorn.run(
        "melies.api.app:create_app",
        host=host,
        port=port,
        factory=True,
    )


@cli.command()
def tui(
    url: Annotated[str, typer.Option(help="Melies FastAPI server URL.")] = "http://127.0.0.1:8080",
    user: Annotated[str, typer.Option(help="Named user profile ID.")] = "default",
    local: Annotated[bool, typer.Option(help="Run the ADK Runner directly in-process.")] = False,
    mode: Annotated[
        DataMode | None,
        typer.Option(help="Override MELIES_DATA_MODE in --local mode."),
    ] = None,
) -> None:
    """Launch the streamlined Textual + Rich chatbot TUI."""
    from melies.tui import HttpMeliesClient, LocalMeliesClient, MeliesTUI
    from melies.tui.client import TUIBackendClient

    if mode is not None:
        os.environ["MELIES_DATA_MODE"] = mode.value
    get_settings.cache_clear()
    settings: MeliesSettings = get_settings()

    client: TUIBackendClient = (
        LocalMeliesClient(settings) if local else HttpMeliesClient(base_url=url)
    )

    app = MeliesTUI(client=client, user_id=user)
    app.run()


@cli.command(name="eval")
def run_eval(
    live: Annotated[
        bool,
        typer.Option(help="Run ADK AgentEvaluator against live Gemini (requires GEMINI_API_KEY)."),
    ] = False,
    evalset: Annotated[
        str,
        typer.Option(help="Path to ADK evalset JSON file."),
    ] = "tests/evals/melies_golden.evalset.json",
) -> None:
    """Execute the Melies two-tier automated evaluation suite."""
    import subprocess
    import sys

    settings = get_settings()
    configure_logging(settings)
    logger = get_logger("melies.cli")

    env = dict(os.environ)
    if live:
        env["MELIES_RUN_LIVE_EVALS"] = "1"
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            "-m",
            "live",
            "tests/evals/test_eval_suite.py",
        ]
    else:
        env["MELIES_DATA_MODE"] = "fixture"
        cmd = [sys.executable, "-m", "pytest", "-v", "tests/evals/test_eval_suite.py"]

    logger.info("cli.eval.starting", live=live, evalset=evalset)
    completed = subprocess.run(cmd, env=env, check=False)  # noqa: S603
    raise typer.Exit(code=completed.returncode)


def main() -> None:
    """Entrypoint registered under `[project.scripts]` in `pyproject.toml`."""
    cli()
