"""Command-line entry point for the quest generation pipeline."""

from __future__ import annotations

import json as jsonlib
from pathlib import Path

import click

from questgen import __version__
from questgen.config import ConfigError, load_config
from questgen.content import resolve_line_dir
from questgen.doctor import format_report, run_doctor
from questgen.schemas import authoring_json_schemas
from questgen.store import write_json
from questgen.validate import format_validation_report, validate_line_directory


def config_option(function):
    return click.option(
        "--config",
        "config_path",
        type=click.Path(dir_okay=False, path_type=Path),
        default=None,
        help="Path to questgen.toml. Defaults to ./questgen.toml.",
    )(function)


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


@cli.group()
def content() -> None:
    """Inspect and validate the authoring content tree."""


@content.command("validate")
@click.argument("line")
@config_option
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def content_validate(line: str, config_path: Path | None, as_json: bool) -> None:
    """Validate a quest line and its episodes.

    LINE is a quest line id under content/quest-lines/, or a path to a line
    directory or its line.json.
    """
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc

    line_dir = resolve_line_dir(config, line)
    if not line_dir.is_dir():
        raise click.ClickException(f"quest line not found: {line_dir}")

    report = validate_line_directory(line_dir)
    if as_json:
        click.echo(jsonlib.dumps(report.to_dict(), indent=2))
    else:
        click.echo(format_validation_report(report, subject=str(line_dir)))

    if not report.ok:
        raise click.exceptions.Exit(1)


@content.command("schema")
@click.option(
    "--output",
    "output_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Write line.schema.json and episode.schema.json into this directory.",
)
def content_schema(output_dir: Path | None) -> None:
    """Print or write the JSON Schemas for authoring documents."""
    schemas = authoring_json_schemas()
    if output_dir is None:
        click.echo(jsonlib.dumps(schemas, indent=2))
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    for name, schema in schemas.items():
        write_json(output_dir / f"{name}.schema.json", schema)
    click.echo(f"wrote {len(schemas)} schemas to {output_dir}")


if __name__ == "__main__":
    cli()
