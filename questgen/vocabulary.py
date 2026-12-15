"""Resolve authoring vocabulary targets against the vocabulary database.

Authoring stores canonical sense IDs.  Generation needs the English and Hebrew
surface forms for those senses, plus their lifecycle state so drafts can be
used but still block publishing.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from questgen.config import Config
from questgen.validate import ValidationReport

ENGLISH = "en"
HEBREW = "he"


@dataclass(frozen=True)
class VocabularyTarget:
    sense_id: int
    english: str | None
    hebrew: str | None
    state: str
    gloss: str | None = None
    part_of_speech: str | None = None


class VocabularyResolver(Protocol):
    def resolve(self, sense_id: int) -> VocabularyTarget | None:
        """Return the target data for a sense id, or ``None`` when missing."""


class SqliteVocabularyResolver:
    """Read-only vocabulary lookups against the application database."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).expanduser()
        if not self.db_path.is_file():
            raise FileNotFoundError(f"vocabulary database not found: {self.db_path}")
        uri = f"file:{self.db_path.as_posix()}?mode=ro"
        try:
            self._db = sqlite3.connect(uri, uri=True)
        except sqlite3.Error as exc:
            raise ValueError(f"cannot open vocabulary database: {exc}") from exc
        self._db.row_factory = sqlite3.Row
        self._language_ids: dict[str, int] = {}
        try:
            tables = {
                row["name"]
                for row in self._db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        except sqlite3.Error as exc:
            self._db.close()
            raise ValueError(f"cannot read vocabulary database: {exc}") from exc
        required = {"languages", "lemma", "lemma_form", "sense", "sense_translation"}
        if not required.issubset(tables):
            self._db.close()
            raise ValueError(
                "vocabulary database is missing tables: "
                + ", ".join(sorted(required - tables))
            )
        self._has_word_type = "word_type" in tables

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> SqliteVocabularyResolver:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def resolve(self, sense_id: int) -> VocabularyTarget | None:
        pos_column = (
            "wt.type AS part_of_speech" if self._has_word_type else "NULL AS part_of_speech"
        )
        pos_join = (
            "LEFT JOIN word_type wt ON wt.id = s.part_of_speech"
            if self._has_word_type
            else ""
        )
        row = self._db.execute(
            f"""
            SELECT s.id AS sense_id, s.gloss, l.language_id, l.state,
                   {pos_column}
            FROM sense s
            JOIN lemma l ON l.id = s.lemma_id
            {pos_join}
            WHERE s.id = ?
            """,
            (sense_id,),
        ).fetchone()
        if row is None:
            return None

        english_id = self._language_id(ENGLISH)
        hebrew_id = self._language_id(HEBREW)
        return VocabularyTarget(
            sense_id=int(row["sense_id"]),
            english=self._form_for_language(int(row["sense_id"]), english_id),
            hebrew=self._form_for_language(int(row["sense_id"]), hebrew_id),
            state=str(row["state"] or "published"),
            gloss=row["gloss"] if isinstance(row["gloss"], str) else None,
            part_of_speech=(
                str(row["part_of_speech"]).strip()
                if isinstance(row["part_of_speech"], str)
                and row["part_of_speech"].strip()
                else None
            ),
        )

    def _language_id(self, charcode: str) -> int | None:
        if charcode in self._language_ids:
            return self._language_ids[charcode]
        row = self._db.execute(
            "SELECT id FROM languages WHERE charcode = ? LIMIT 1",
            (charcode,),
        ).fetchone()
        language_id = int(row["id"]) if row is not None else None
        if language_id is not None:
            self._language_ids[charcode] = language_id
        return language_id

    def _form_for_language(self, sense_id: int, language_id: int | None) -> str | None:
        if language_id is None:
            return None
        row = self._db.execute(
            """
            SELECT lf.value
            FROM sense s
            JOIN lemma l ON l.id = s.lemma_id
            JOIN lemma_form lf ON lf.lemma_id = l.id
            WHERE s.id = ? AND l.language_id = ?
            ORDER BY lf.is_primary DESC, lf.id ASC
            LIMIT 1
            """,
            (sense_id, language_id),
        ).fetchone()
        if row is not None and isinstance(row["value"], str) and row["value"].strip():
            return row["value"].strip()

        translated = self._translated_sense_id(sense_id, language_id)
        if translated is None:
            return None
        row = self._db.execute(
            """
            SELECT lf.value
            FROM sense s
            JOIN lemma l ON l.id = s.lemma_id
            JOIN lemma_form lf ON lf.lemma_id = l.id
            WHERE s.id = ?
            ORDER BY lf.is_primary DESC, lf.id ASC
            LIMIT 1
            """,
            (translated,),
        ).fetchone()
        if row is not None and isinstance(row["value"], str) and row["value"].strip():
            return row["value"].strip()
        return None

    def _translated_sense_id(self, sense_id: int, language_id: int) -> int | None:
        row = self._db.execute(
            """
            SELECT st.target_sense_id AS sense_id
            FROM sense_translation st
            JOIN sense target ON target.id = st.target_sense_id
            JOIN lemma target_lemma ON target_lemma.id = target.lemma_id
            WHERE st.source_sense_id = ? AND target_lemma.language_id = ?
            ORDER BY st.id ASC
            LIMIT 1
            """,
            (sense_id, language_id),
        ).fetchone()
        if row is not None:
            return int(row["sense_id"])

        row = self._db.execute(
            """
            SELECT st.source_sense_id AS sense_id
            FROM sense_translation st
            JOIN sense source ON source.id = st.source_sense_id
            JOIN lemma source_lemma ON source_lemma.id = source.lemma_id
            WHERE st.target_sense_id = ? AND source_lemma.language_id = ?
            ORDER BY st.id ASC
            LIMIT 1
            """,
            (sense_id, language_id),
        ).fetchone()
        return int(row["sense_id"]) if row is not None else None


def build_vocabulary_resolver(config: Config) -> SqliteVocabularyResolver | None:
    """Build the database resolver when the configured database exists."""
    db_path = config.resolve(config.paths.db)
    if not db_path.is_file():
        return None
    try:
        return SqliteVocabularyResolver(db_path)
    except (sqlite3.Error, ValueError):
        return None


def resolve_targets(
    resolver: VocabularyResolver | None,
    sense_ids: Sequence[int],
    *,
    strict: bool = False,
) -> tuple[list[VocabularyTarget], ValidationReport]:
    """Resolve sense ids, reporting missing and unpublished vocabulary.

    Missing English or Hebrew forms are warnings by default so an author can
    keep generating and reviewing with single-language draft targets.  Set
    ``strict=True`` at the publish gate, where the runtime needs both
    languages.
    """
    report = ValidationReport()
    targets: list[VocabularyTarget] = []
    for sense_id in sense_ids:
        target = resolver.resolve(sense_id) if resolver is not None else None
        if target is None:
            report.error(
                "target_vocabulary_missing",
                f"target sense is not in the vocabulary database: {sense_id}",
                path=f"targets[sense_id={sense_id}]",
            )
            continue
        targets.append(target)
        if target.state != "published":
            report.warning(
                "target_vocabulary_draft",
                f"target sense {sense_id} is {target.state}; publishing stays blocked",
                path=f"targets[sense_id={sense_id}]",
            )
        if not target.english:
            _missing_form(
                report,
                strict,
                "target_vocabulary_english_missing",
                f"target sense {sense_id} has no English form",
                sense_id,
            )
        if not target.hebrew:
            _missing_form(
                report,
                strict,
                "target_vocabulary_hebrew_missing",
                f"target sense {sense_id} has no Hebrew form",
                sense_id,
            )
    return targets, report


def _missing_form(
    report: ValidationReport,
    strict: bool,
    code: str,
    message: str,
    sense_id: int,
) -> None:
    path = f"targets[sense_id={sense_id}]"
    if strict:
        report.error(code, message, path=path)
    else:
        report.warning(code, message, path=path)


__all__ = [
    "ENGLISH",
    "HEBREW",
    "SqliteVocabularyResolver",
    "VocabularyResolver",
    "VocabularyTarget",
    "build_vocabulary_resolver",
    "resolve_targets",
]
