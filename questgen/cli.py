"""Command-line entry point for the quest generation pipeline."""

from __future__ import annotations

import json as jsonlib
from pathlib import Path

import click

from questgen import __version__
from questgen.config import ConfigError, load_config
from questgen.doctor import format_report, run_doctor


@click.group()
@click.version_option(version=__version__, prog_name="questgen")
def cli() -> None:
    """Quest authoring and generation commands."""


@cli.command()
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path to questgen.toml. Defaults to ./questgen.toml.",
)
@click.option("--offline", is_flag=True, help="Skip Ollama and GPU checks.")
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@click.option("--base-url", default=None, help="Override the Ollama base URL.")
@click.option(
    "--db",
    "db_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Override the SQLite database path.",
)
def doctor(
    config_path: Path | None,
    offline: bool,
    as_json: bool,
    base_url: str | None,
    db_path: Path | None,
) -> None:
    """Check the local environment and required models."""
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc

    report = run_doctor(
        config,
        offline=offline,
        base_url=base_url,
        db_path=db_path,
    )

    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(format_report(report))

    if not report.ok:
        raise click.exceptions.Exit(1)


if __name__ == "__main__":
    cli()
