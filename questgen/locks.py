"""Advisory edit locks for authoring files.

The lock is an exclusive OS file lock on a file under ``.local/questgen/locks``.
It is used to stop two editors or a running generation job from touching the
same episode at once.  The lock is advisory: callers that do not acquire it can
still write, so every save also supports an expected-content-hash check.

POSIX uses ``fcntl.flock``.  Windows has no ``fcntl`` module, so the same
behaviour is implemented with ``msvcrt.locking`` on the first byte of the lock
file.
"""

from __future__ import annotations

import errno
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from questgen.config import Config

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows
    fcntl = None  # type: ignore[assignment]

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - exercised on POSIX
    msvcrt = None  # type: ignore[assignment]


class LockError(RuntimeError):
    """Raised when a lock is already held."""


# Errors that mean "the lock is held by someone else" rather than a real
# filesystem problem.  Windows uses EACCES (and occasionally EDEADLK), POSIX
# uses EAGAIN/EWOULDBLOCK.
_CONTENTION_ERRNOS = {
    errno.EACCES,
    errno.EAGAIN,
    getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
    getattr(errno, "EDEADLK", errno.EACCES),
}


def _acquire_posix(handle, blocking: bool) -> None:
    flags = fcntl.LOCK_EX
    if not blocking:
        flags |= fcntl.LOCK_NB
    fcntl.flock(handle.fileno(), flags)


def _acquire_windows(handle, blocking: bool) -> None:
    # ``msvcrt.locking`` counts bytes from the current file position.  Always
    # lock the first byte, whether or not the file already has content.
    handle.seek(0)
    if blocking:
        # ``LK_LOCK`` gives up after about ten seconds.  Retry so that blocking
        # callers wait for as long as they would on POSIX.
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError as exc:
                if exc.errno not in _CONTENTION_ERRNOS:
                    raise
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        if exc.errno in _CONTENTION_ERRNOS:
            raise LockError("lock is already held") from exc
        raise


def _release_posix(handle) -> None:
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _release_windows(handle) -> None:
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def file_lock(path: Path, *, blocking: bool = False) -> Iterator[None]:
    """Hold an exclusive lock on ``path`` for the duration of the block."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if fcntl is not None:
                _acquire_posix(handle, blocking)
            elif msvcrt is not None:
                _acquire_windows(handle, blocking)
            else:  # pragma: no cover - no supported platform
                raise LockError("file locking is not supported on this platform")
        except LockError as exc:
            raise LockError(f"lock is already held: {path}") from exc
        except OSError as exc:
            if exc.errno in _CONTENTION_ERRNOS:
                raise LockError(f"lock is already held: {path}") from exc
            raise
        try:
            yield
        finally:
            if fcntl is not None:
                _release_posix(handle)
            elif msvcrt is not None:
                _release_windows(handle)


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
