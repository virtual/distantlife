"""Helpers shared by generation tasks."""

from __future__ import annotations

from datetime import datetime, timezone

from questgen.client import LLMClient
from questgen.validate import ValidationReport


def utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def model_digest(client: LLMClient, model: str) -> str | None:
    try:
        models = client.list_models()
    except Exception:  # metadata lookup must never fail generation
        return None
    for info in models:
        if info.name == model or info.name.split(":")[0] == model:
            return info.digest
    return None


def retry_prompt(base_prompt: str, report: ValidationReport) -> str:
    lines = []
    for issue in report.errors:
        location = f"{issue.path}: " if issue.path else ""
        lines.append(f"- {location}{issue.message}")
    return (
        f"{base_prompt}\n\nThe previous response was rejected:\n"
        + "\n".join(lines)
        + "\nReturn a corrected JSON object."
    )


__all__ = ["model_digest", "retry_prompt", "utc_timestamp"]
