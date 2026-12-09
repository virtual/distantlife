-- Quest generation backgrounds jobs.
-- One active job per episode (or line summary) is enforced by a partial index.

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
