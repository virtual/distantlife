"""Prompt rendering for generation tasks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, TemplateNotFound

from questgen.config import Config


class PromptError(RuntimeError):
    """Raised when a prompt template is missing or cannot be rendered."""


def render_prompt(config: Config, name: str, context: dict[str, Any]) -> str:
    directory: Path = config.resolve(config.paths.prompts)
    if not directory.is_dir():
        raise PromptError(f"prompt directory not found: {directory}")

    environment = Environment(
        loader=FileSystemLoader(str(directory)),
        autoescape=False,
        trim_blocks=False,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    try:
        template = environment.get_template(name)
    except TemplateNotFound as exc:
        raise PromptError(f"prompt template not found: {directory / name}") from exc
    return template.render(**context)


__all__ = ["PromptError", "render_prompt"]
