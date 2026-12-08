"""Read and write quest authoring content.

Content lives under ``content/quest-lines/<line-id>/`` with one ``line.json``
and an ``episodes/`` directory.  Writes are atomic and can be guarded by a
content hash so two editors cannot silently overwrite each other.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from questgen.config import Config
from questgen.schemas import Episode, Line
from questgen.store import (
    StoreError,
    content_hash,
    read_json,
    write_json,
)

LINE_FILE_NAME = "line.json"
EPISODES_DIR_NAME = "episodes"
QUEST_LINES_DIR_NAME = "quest-lines"


class ContentError(StoreError):
    """Raised when authoring content is missing or malformed."""


class StaleContentError(ContentError):
    """Raised when a save is based on an outdated content hash."""


@dataclass(frozen=True)
class LineBundle:
    line: Line
    episodes: dict[str, Episode]
    line_path: Path
    episode_paths: dict[str, Path]

    @property
    def line_dir(self) -> Path:
        return self.line_path.parent

    def episode_path(self, episode_id: str) -> Path:
        return self.episode_paths[episode_id]


def quest_lines_root(config: Config) -> Path:
    return config.resolve(config.paths.content) / QUEST_LINES_DIR_NAME


def resolve_line_dir(config: Config, target: str | Path) -> Path:
    """Resolve a quest line id or a path to its directory or ``line.json``."""
    candidate = Path(target).expanduser()
    if candidate.exists():
        return candidate.parent if candidate.is_file() else candidate
    return quest_lines_root(config) / str(target)


def line_path(line_dir: Path) -> Path:
    return line_dir / LINE_FILE_NAME


def episode_path(line_dir: Path, episode_id: str) -> Path:
    return line_dir / EPISODES_DIR_NAME / f"{episode_id}.json"


def list_episode_files(line_dir: Path) -> dict[str, Path]:
    """Return ``{episode_id: path}`` for every episode file on disk."""
    directory = line_dir / EPISODES_DIR_NAME
    if not directory.is_dir():
        return {}
    return {path.stem: path for path in sorted(directory.glob("*.json"))}


def read_line(path: Path) -> Line:
    try:
        return Line.model_validate(read_json(path))
    except ValidationError as exc:
        raise ContentError(f"invalid line content in {path}: {exc}") from exc


def read_episode(path: Path) -> Episode:
    try:
        return Episode.model_validate(read_json(path))
    except ValidationError as exc:
        raise ContentError(f"invalid episode content in {path}: {exc}") from exc


def load_bundle(line_dir: Path) -> LineBundle:
    """Load a line and every episode listed in ``episode_order``."""
    line = read_line(line_path(line_dir))
    paths = list_episode_files(line_dir)
    episodes: dict[str, Episode] = {}
    selected_paths: dict[str, Path] = {}
    for episode_id in line.episode_order:
        path = paths.get(episode_id)
        if path is None:
            raise ContentError(f"episode file missing: {episode_path(line_dir, episode_id)}")
        episodes[episode_id] = read_episode(path)
        selected_paths[episode_id] = path
    return LineBundle(
        line=line,
        episodes=episodes,
        line_path=line_path(line_dir),
        episode_paths=selected_paths,
    )


def serialize_line(line: Line) -> dict[str, Any]:
    return line.model_dump(mode="json", exclude_none=True)


def serialize_episode(episode: Episode) -> dict[str, Any]:
    return episode.model_dump(mode="json", exclude_none=True)


def line_content_hash(line: Line) -> str:
    return content_hash(serialize_line(line))


def episode_content_hash(episode: Episode) -> str:
    return content_hash(serialize_episode(episode))


def save_line(line: Line, path: Path, *, expected_hash: str | None = None) -> str:
    """Atomically save a line and return its new content hash."""
    return _save_model(serialize_line(line), path, expected_hash)


def save_episode(episode: Episode, path: Path, *, expected_hash: str | None = None) -> str:
    """Atomically save an episode and return its new content hash."""
    return _save_model(serialize_episode(episode), path, expected_hash)


def _save_model(value: dict[str, Any], path: Path, expected_hash: str | None) -> str:
    if expected_hash is not None:
        current = file_content_hash(path)
        if current != expected_hash:
            raise StaleContentError(
                f"content changed since it was loaded: {path} "
                f"(expected {expected_hash}, found {current or 'no file'})"
            )
    write_json(path, value)
    return content_hash(value)


def file_content_hash(path: Path) -> str | None:
    """Return the normalized content hash of a JSON file, or ``None``."""
    try:
        return content_hash(read_json(path))
    except StoreError:
        return None


def dumps_model(model: Line | Episode) -> str:
    payload = model.model_dump(mode="json", exclude_none=True)
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


__all__ = [
    "EPISODES_DIR_NAME",
    "LINE_FILE_NAME",
    "QUEST_LINES_DIR_NAME",
    "ContentError",
    "LineBundle",
    "StaleContentError",
    "dumps_model",
    "episode_content_hash",
    "episode_path",
    "file_content_hash",
    "line_content_hash",
    "line_path",
    "list_episode_files",
    "load_bundle",
    "quest_lines_root",
    "read_episode",
    "read_line",
    "resolve_line_dir",
    "save_episode",
    "save_line",
    "serialize_episode",
    "serialize_line",
]
