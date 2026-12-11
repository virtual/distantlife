"""Durable SQLite job queue for quest generation.

The queue is intentionally small: one table, one worker loop, and a partial
unique index that allows only one active job per episode (or per line summary).
Every transition is a separate short transaction so a crashed worker can be
detected from its heartbeat and marked failed without touching content.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from questgen.tasks.common import utc_timestamp

JobState = Literal["queued", "running", "done", "failed", "cancelled"]
JobKind = Literal["english", "hebrew", "summary", "quiz"]

ACTIVE_STATES = ("queued", "running")
JOB_KINDS: tuple[str, ...] = ("english", "hebrew", "summary", "quiz")
JOB_STATES: tuple[str, ...] = ("queued", "running", "done", "failed", "cancelled")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS quest_generation_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('english', 'hebrew', 'summary', 'quiz')),
    line_id TEXT NOT NULL,
    episode_id TEXT,
    locale TEXT,
    scope_key TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    progress INTEGER NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    message TEXT NOT NULL DEFAULT '',
    error TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    heartbeat_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_quest_generation_jobs_active_scope
    ON quest_generation_jobs(scope_key)
    WHERE state IN ('queued', 'running');

CREATE INDEX IF NOT EXISTS idx_quest_generation_jobs_state
    ON quest_generation_jobs(state, id);

CREATE INDEX IF NOT EXISTS idx_quest_generation_jobs_line
    ON quest_generation_jobs(line_id, episode_id);
"""


class JobStoreError(RuntimeError):
    """Raised when a job cannot be created or updated."""


class ActiveJobExists(JobStoreError):
    """Raised when an episode already has a queued or running job."""


def _use_rollback_journal(connection: sqlite3.Connection) -> None:
    """Keep the queue on the portable rollback journal.

    WAL mode needs shared-memory files that fail on some filesystems, most
    notably the DrvFs/9p mounts WSL uses for ``/mnt/<drive>`` paths.  The queue
    is low-concurrency (one worker plus short Flask writes), so the rollback
    journal plus a busy timeout is enough and works everywhere.
    """
    try:
        connection.execute("PRAGMA journal_mode = DELETE")
    except sqlite3.OperationalError:
        # Another process may be holding the database open.  Keep whatever
        # mode is already in effect rather than refusing to start the worker.
        pass


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    line_id: str
    episode_id: str | None
    locale: str | None
    scope_key: str
    state: str
    progress: int
    message: str
    error: str | None
    payload: dict[str, Any] = field(default_factory=dict)
    attempts: int = 0
    cancel_requested: bool = False
    created_at: str = ""
    updated_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    heartbeat_at: str | None = None


class JobStore:
    """Open-per-operation SQLite queue.

    No connection is kept between calls, which keeps the store usable from
    Flask threads and a separate worker process at the same time.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) == ":memory:":
            raise JobStoreError(
                "JobStore needs a persistent database path; use a file for an "
                "in-memory-style test database"
            )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path), timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA foreign_keys = ON")
        _use_rollback_journal(connection)
        return connection

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection that commits or rolls back and always closes."""
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def init_schema(self) -> None:
        with self._session() as connection:
            connection.executescript(SCHEMA_SQL)

    def enqueue(
        self,
        *,
        kind: str,
        line_id: str,
        episode_id: str | None = None,
        locale: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> Job:
        if kind not in JOB_KINDS:
            raise JobStoreError(f"unknown job kind: {kind}")
        if kind != "summary" and not episode_id:
            raise JobStoreError(f"{kind} jobs require an episode id")

        scope = _scope_key(line_id, episode_id)
        now = utc_timestamp()
        try:
            with self._session() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO quest_generation_jobs (
                        kind, line_id, episode_id, locale, scope_key, state,
                        progress, message, payload, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?)
                    """,
                    (
                        kind,
                        line_id,
                        episode_id,
                        locale,
                        scope,
                        "queued",
                        json.dumps(payload or {}, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                job_id = cursor.lastrowid
        except sqlite3.IntegrityError as exc:
            raise ActiveJobExists(
                f"an active job already exists for {scope}"
            ) from exc
        job = self.get(job_id)
        assert job is not None
        return job

    def get(self, job_id: int) -> Job | None:
        with self._session() as connection:
            row = connection.execute(
                "SELECT * FROM quest_generation_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return _job_from_row(row) if row else None

    def list_jobs(
        self,
        *,
        state: str | None = None,
        line_id: str | None = None,
        episode_id: str | None = None,
        limit: int = 50,
    ) -> list[Job]:
        clauses = []
        parameters: list[Any] = []
        if state is not None:
            clauses.append("state = ?")
            parameters.append(state)
        if line_id is not None:
            clauses.append("line_id = ?")
            parameters.append(line_id)
        if episode_id is not None:
            clauses.append("episode_id = ?")
            parameters.append(episode_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        parameters.append(max(1, limit))
        with self._session() as connection:
            rows = connection.execute(
                f"SELECT * FROM quest_generation_jobs{where} ORDER BY id DESC LIMIT ?",
                parameters,
            ).fetchall()
        return [_job_from_row(row) for row in rows]

    def active_job(
        self,
        *,
        line_id: str,
        episode_id: str | None = None,
    ) -> Job | None:
        with self._session() as connection:
            row = connection.execute(
                """
                SELECT * FROM quest_generation_jobs
                WHERE scope_key = ? AND state IN ('queued', 'running')
                ORDER BY id LIMIT 1
                """,
                (_scope_key(line_id, episode_id),),
            ).fetchone()
        return _job_from_row(row) if row else None

    def claim_next(self, *, max_concurrency: int = 1) -> Job | None:
        if max_concurrency <= 0:
            return None
        now = utc_timestamp()
        with self._session() as connection:
            connection.execute("BEGIN IMMEDIATE")
            running = connection.execute(
                "SELECT COUNT(*) FROM quest_generation_jobs WHERE state = 'running'"
            ).fetchone()[0]
            if running >= max_concurrency:
                return None
            row = connection.execute(
                """
                SELECT id FROM quest_generation_jobs
                WHERE state = 'queued'
                ORDER BY id LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            job_id = row["id"]
            connection.execute(
                """
                UPDATE quest_generation_jobs
                SET state = 'running',
                    attempts = attempts + 1,
                    progress = 0,
                    message = 'running',
                    error = NULL,
                    started_at = ?,
                    heartbeat_at = ?,
                    updated_at = ?
                WHERE id = ? AND state = 'queued'
                """,
                (now, now, now, job_id),
            )
        return self.get(job_id)

    def heartbeat(
        self,
        job_id: int,
        *,
        progress: int | None = None,
        message: str | None = None,
    ) -> None:
        now = utc_timestamp()
        assignments = ["heartbeat_at = ?", "updated_at = ?"]
        parameters: list[Any] = [now, now]
        if progress is not None:
            if not 0 <= progress <= 100:
                raise JobStoreError("progress must be between 0 and 100")
            assignments.append("progress = ?")
            parameters.append(progress)
        if message is not None:
            assignments.append("message = ?")
            parameters.append(message)
        parameters.append(job_id)
        with self._session() as connection:
            connection.execute(
                f"UPDATE quest_generation_jobs SET {', '.join(assignments)} "
                "WHERE id = ? AND state = 'running'",
                parameters,
            )

    def complete(self, job_id: int, *, message: str = "done") -> None:
        now = utc_timestamp()
        with self._session() as connection:
            connection.execute(
                """
                UPDATE quest_generation_jobs
                SET state = 'done', progress = 100, message = ?,
                    finished_at = ?, updated_at = ?
                WHERE id = ? AND state = 'running'
                """,
                (message, now, now, job_id),
            )

    def fail(self, job_id: int, error: str, *, message: str = "failed") -> None:
        now = utc_timestamp()
        with self._session() as connection:
            connection.execute(
                """
                UPDATE quest_generation_jobs
                SET state = 'failed', message = ?, error = ?,
                    finished_at = ?, updated_at = ?
                WHERE id = ? AND state IN ('queued', 'running')
                """,
                (message, error, now, now, job_id),
            )

    def cancel(self, job_id: int) -> Job | None:
        now = utc_timestamp()
        job = self.get(job_id)
        if job is None:
            return None
        if job.state == "queued":
            with self._session() as connection:
                connection.execute(
                    """
                    UPDATE quest_generation_jobs
                    SET state = 'cancelled', message = 'cancelled',
                        finished_at = ?, updated_at = ?
                    WHERE id = ? AND state = 'queued'
                    """,
                    (now, now, job_id),
                )
        elif job.state == "running":
            with self._session() as connection:
                connection.execute(
                    """
                    UPDATE quest_generation_jobs
                    SET cancel_requested = 1, message = 'cancelling',
                        updated_at = ?
                    WHERE id = ? AND state = 'running'
                    """,
                    (now, job_id),
                )
        return self.get(job_id)

    def mark_cancelled(self, job_id: int, *, message: str = "cancelled") -> None:
        now = utc_timestamp()
        with self._session() as connection:
            connection.execute(
                """
                UPDATE quest_generation_jobs
                SET state = 'cancelled', message = ?, finished_at = ?, updated_at = ?
                WHERE id = ? AND state = 'running'
                """,
                (message, now, now, job_id),
            )

    def is_cancel_requested(self, job_id: int) -> bool:
        with self._session() as connection:
            row = connection.execute(
                "SELECT cancel_requested FROM quest_generation_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return bool(row and row["cancel_requested"])

    def recover_stale(self, *, stale_after_seconds: int = 300) -> int:
        cutoff = _timestamp(
            datetime.now(timezone.utc) - timedelta(seconds=max(0, stale_after_seconds))
        )
        now = utc_timestamp()
        with self._session() as connection:
            cursor = connection.execute(
                """
                UPDATE quest_generation_jobs
                SET state = 'failed', message = 'recovered',
                    error = 'worker stopped before completing the job',
                    finished_at = ?, updated_at = ?
                WHERE state = 'running'
                  AND (heartbeat_at IS NULL OR heartbeat_at < ?)
                """,
                (now, now, cutoff),
            )
        return cursor.rowcount

    def count(self, *, state: str | None = None) -> int:
        with self._session() as connection:
            if state is None:
                row = connection.execute(
                    "SELECT COUNT(*) FROM quest_generation_jobs"
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT COUNT(*) FROM quest_generation_jobs WHERE state = ?",
                    (state,),
                ).fetchone()
        return row[0]


def _scope_key(line_id: str, episode_id: str | None) -> str:
    return f"{line_id}/{episode_id}" if episode_id else f"{line_id}/line"


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def _job_from_row(row: sqlite3.Row) -> Job:
    payload = {}
    if row["payload"]:
        try:
            payload = json.loads(row["payload"])
        except json.JSONDecodeError:
            payload = {}
    return Job(
        id=row["id"],
        kind=row["kind"],
        line_id=row["line_id"],
        episode_id=row["episode_id"],
        locale=row["locale"],
        scope_key=row["scope_key"],
        state=row["state"],
        progress=row["progress"],
        message=row["message"],
        error=row["error"],
        payload=payload,
        attempts=row["attempts"],
        cancel_requested=bool(row["cancel_requested"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        heartbeat_at=row["heartbeat_at"],
    )


__all__ = [
    "ACTIVE_STATES",
    "JOB_KINDS",
    "JOB_STATES",
    "SCHEMA_SQL",
    "ActiveJobExists",
    "Job",
    "JobKind",
    "JobState",
    "JobStore",
    "JobStoreError",
]
