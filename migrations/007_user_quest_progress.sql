-- Per-line quest progression and the 24-hour daily unlock cooldown.
-- Episode completions remain in user_completed_episodes; this table stores the
-- per-line cooldown derived from the most recent newly completed episode.

CREATE TABLE IF NOT EXISTS user_quest_progress (
    user_id INTEGER NOT NULL,
    quest_line_id TEXT NOT NULL,
    last_completed_at TEXT,
    next_unlock_at TEXT,
    PRIMARY KEY (user_id, quest_line_id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);

CREATE INDEX IF NOT EXISTS idx_user_quest_progress_unlock
    ON user_quest_progress(user_id, next_unlock_at);
