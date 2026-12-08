"""Shared fixtures for questgen vocabulary tests (not collected by unittest)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE languages (id INTEGER PRIMARY KEY, charcode TEXT);
CREATE TABLE lemma (
    id INTEGER PRIMARY KEY,
    language_id INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'published'
);
CREATE TABLE lemma_form (
    id INTEGER PRIMARY KEY,
    lemma_id INTEGER NOT NULL,
    value TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE sense (
    id INTEGER PRIMARY KEY,
    lemma_id INTEGER NOT NULL,
    gloss TEXT
);
CREATE TABLE sense_translation (
    id INTEGER PRIMARY KEY,
    source_sense_id INTEGER NOT NULL,
    target_sense_id INTEGER NOT NULL
);
"""


def create_vocabulary_db(path: Path) -> Path:
    """Create a tiny bilingual vocabulary database.

    English: sense 10 = garden, sense 11 = seed.
    Hebrew: sense 20 = garden (published), sense 30 = seed (draft).
    Also includes the garden-adventure fixture targets 136 (hunger) and 140 (garden).
    """
    db = sqlite3.connect(path)
    try:
        db.executescript(SCHEMA)
        db.executemany(
            "INSERT INTO languages (id, charcode) VALUES (?, ?)",
            [(1, "en"), (2, "he")],
        )
        db.executemany(
            "INSERT INTO lemma (id, language_id, state) VALUES (?, ?, ?)",
            [
                (100, 1, "published"),
                (101, 1, "published"),
                (135, 1, "published"),
                (139, 1, "published"),
                (200, 2, "published"),
                (201, 2, "draft"),
                (136, 2, "published"),
                (140, 2, "published"),
            ],
        )
        db.executemany(
            "INSERT INTO lemma_form (id, lemma_id, value, is_primary) VALUES (?, ?, ?, ?)",
            [
                (1000, 100, "garden", 1),
                (1001, 101, "seed", 1),
                (1035, 135, "hunger", 1),
                (1039, 139, "garden", 1),
                (2000, 200, "גן", 1),
                (2001, 201, "זרע", 1),
                (2036, 136, "רעב", 1),
                (2040, 140, "גן", 1),
            ],
        )
        db.executemany(
            "INSERT INTO sense (id, lemma_id, gloss) VALUES (?, ?, ?)",
            [
                (10, 100, "garden"),
                (11, 101, "seed"),
                (135, 135, "hunger"),
                (139, 139, "garden"),
                (20, 200, "garden"),
                (30, 201, "seed"),
                (136, 136, "hunger"),
                (140, 140, "garden"),
            ],
        )
        db.executemany(
            "INSERT INTO sense_translation (id, source_sense_id, target_sense_id) "
            "VALUES (?, ?, ?)",
            [
                (1, 20, 10),
                (2, 30, 11),
                (3, 136, 135),
                (4, 140, 139),
            ],
        )
        db.commit()
    finally:
        db.close()
    return path
