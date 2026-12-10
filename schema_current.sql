-- Canonical Distant Life schema (structure only).
-- Generated from: distantlife.db
-- Regenerate with: python scripts/db_init.py dump-schema --db <db> --out schema_current.sql
--
-- Archived tables from the lemma cutover are intentionally excluded.

CREATE TABLE `languages` (
  `id` integer,
  `charcode` varchar(255),
  `dir` varchar(255),
  `name` varchar(255),
  `bodyclass` varchar(255), localization varchar(10),
  PRIMARY KEY(id)
);

CREATE TABLE lemma (
    id INTEGER PRIMARY KEY,
    language_id INTEGER NOT NULL,
    pos_id INTEGER REFERENCES word_type(id),
    pronunciation TEXT,
    audiopath TEXT,
    legacy_word_id INTEGER UNIQUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
, state TEXT NOT NULL DEFAULT 'published' CHECK (state IN ('draft', 'review', 'approved', 'published', 'archived')), archived_at TIMESTAMP);

CREATE TABLE lemma_form (
    id INTEGER PRIMARY KEY,
    lemma_id INTEGER NOT NULL,
    language_id INTEGER NOT NULL,
    form_type TEXT NOT NULL DEFAULT 'surface',
    script TEXT,
    value TEXT NOT NULL,
    search_key TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(lemma_id, value)
);

CREATE TABLE `owners` (
  `id` integer,
  `owner_id` integer,
  `pet_id` integer,
  PRIMARY KEY(id)
);

CREATE TABLE `pet_types` (
  `id` integer,
  `imgsrc` varchar(255),
  `pet_type` varchar(255), `exp_required` integer, default_unlocked INTEGER NOT NULL DEFAULT 0, default_gender TEXT NOT NULL DEFAULT 'random',
  PRIMARY KEY(id)
);

CREATE TABLE `pets` (
  `id` integer,
  `type` integer,
  `name` varchar(255),
  `created` timestamp,
  `exp` integer, gender TEXT NOT NULL DEFAULT 'neutral',
  PRIMARY KEY(id)
);

CREATE TABLE sense (
    id INTEGER PRIMARY KEY,
    lemma_id INTEGER NOT NULL,
    gloss TEXT,
    part_of_speech INTEGER REFERENCES word_type(id),
    is_primary INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE sense_translation (
    id INTEGER PRIMARY KEY,
    source_sense_id INTEGER NOT NULL,
    target_sense_id INTEGER NOT NULL,
    relation_type TEXT NOT NULL DEFAULT 'exact',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source_sense_id, target_sense_id)
);

CREATE TABLE set_item (
    id INTEGER PRIMARY KEY,
    word_set_id INTEGER NOT NULL,
    sense_id INTEGER NOT NULL,
    prompt_mode TEXT NOT NULL DEFAULT 'show_all_forms',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(word_set_id, sense_id)
);

CREATE TABLE `sets_learned` (
  `id` integer,
  `subject` varchar(255),
  `user_id` integer,
  `wordsets` integer,
  `started` timestamp,
  `completed` timestamp,
  PRIMARY KEY(id)
);

CREATE TABLE user_completed_episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                quest_id TEXT NOT NULL,
                episode_id TEXT NOT NULL,
                completed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, quest_id, episode_id)
            );

CREATE TABLE user_quest_progress (
    user_id INTEGER NOT NULL,
    quest_line_id TEXT NOT NULL,
    last_completed_at TEXT,
    next_unlock_at TEXT,
    PRIMARY KEY (user_id, quest_line_id),
    FOREIGN KEY(user_id) REFERENCES users(id)
);

CREATE INDEX idx_user_quest_progress_unlock
    ON user_quest_progress(user_id, next_unlock_at);

CREATE TABLE user_pet_unlocks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  pet_type_id INTEGER NOT NULL,
  unlocked_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, pet_type_id),
  FOREIGN KEY(user_id) REFERENCES users(id),
  FOREIGN KEY(pet_type_id) REFERENCES pet_types(id)
);

CREATE TABLE `users` (
  `id` integer,
  `username` varchar(255) NOT NULL,
  `full_name` varchar(255),
  `password` hash,
  `email` varchar(255),
  `created_at` timestamp,
  `last_login` timestamp,
  `preferred_lang` integer,
  `learning_lang` integer, `active_pet_id` integer, roles int,
  PRIMARY KEY(id)
);

CREATE TABLE `word_images` (
  `id` integer,
  `imgsrc` varchar,
  PRIMARY KEY(id)
);

CREATE TABLE `word_sets` (
  `id` integer,
  `imgsrc` varchar(255), language_id integer, `set_name_word_id` id, set_name_sense_id INTEGER,
  PRIMARY KEY(id)
);

CREATE TABLE `word_type` (
  `id` integer,
  `type` varchar(255) COLLATE NOCASE NOT NULL UNIQUE,
  PRIMARY KEY(id)
);

CREATE TABLE `words_learned` (
  `id` integer,
  `user_id` integer,
  `word` integer,
  `sets_learned_id` integer,
  `learned` boolean, sense_id INTEGER,
  PRIMARY KEY(id)
);

CREATE INDEX idx_lemma_form_lemma ON lemma_form(lemma_id);

CREATE INDEX idx_lemma_form_search ON lemma_form(search_key, language_id);

CREATE INDEX idx_lemma_language ON lemma(language_id);

CREATE INDEX idx_lemma_legacy_word ON lemma(legacy_word_id);

CREATE INDEX idx_lemma_state ON lemma(state);

CREATE INDEX idx_sense_lemma ON sense(lemma_id);

CREATE INDEX idx_sense_translation_source ON sense_translation(source_sense_id);

CREATE INDEX idx_sense_translation_target ON sense_translation(target_sense_id);

CREATE INDEX idx_set_item_set ON set_item(word_set_id);

CREATE INDEX idx_user_pet_unlocks_pet_type_id ON user_pet_unlocks(pet_type_id);

CREATE INDEX idx_user_pet_unlocks_user_id ON user_pet_unlocks(user_id);

CREATE UNIQUE INDEX username ON users (username);

CREATE TABLE quest_generation_jobs (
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

CREATE UNIQUE INDEX idx_quest_generation_jobs_active_scope
    ON quest_generation_jobs(scope_key)
    WHERE state IN ('queued', 'running');

CREATE INDEX idx_quest_generation_jobs_state
    ON quest_generation_jobs(state, id);

CREATE INDEX idx_quest_generation_jobs_line
    ON quest_generation_jobs(line_id, episode_id);
