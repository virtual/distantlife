"""Advisory edit locks for authoring files.

The lock is a ``flock`` on a file under ``.local/questgen/locks``.  It is used
to stop two editors or a running generation job from touching the same episode
at once.  The lock is advisory: callers that do not acquire it can still write,
so every save also supports an expected-content-hash check.
"""

from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from questgen.config import Config


class LockError(RuntimeError):
    """Raised when a lock is already held."""


@contextmanager
def file_lock(path: Path, *, blocking: bool = False) -> Iterator[None]:
    """Hold an exclusive lock on ``path`` for the duration of the block."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(handle.fileno(), flags)
        except BlockingIOError as exc:
            raise LockError(f"lock is already held: {path}") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def episode_lock_path(config: Config, episode_id: str) -> Path:
    return config.resolve(config.paths.locks) / f"{episode_id}.lock"


@contextmanager
def episode_lock(
    config: Config,
    episode_id: str,
    *,
    blocking: bool = False,
) -> Iterator[None]:
    with file_lock(episode_lock_path(config, episode_id), blocking=blocking):
        yield


__all__ = [
    "LockError",
    "episode_lock",
    "episode_lock_path",
    "file_lock",
]
