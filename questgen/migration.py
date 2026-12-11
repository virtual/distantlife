"""Import legacy runtime quests into the authoring content tree.

The migration reads the existing ``quests/`` tree, merges the English and
Hebrew locale files into one ordered line, drops the legacy quiz questions,
builds deterministic quiz drafts from the imported sentences, and resolves
vocabulary targets against the application database.

Imported content is written for review, never approved.  Existing published
runtime JSON is left untouched; publishing happens later from the admin UI or
``questgen publish``.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from questgen.config import Config
from questgen.content import (
    EPISODES_DIR_NAME,
    QUEST_LINES_DIR_NAME,
    episode_path,
    line_path,
    quest_lines_root,
    save_episode,
    save_line,
)
from questgen.hebrew_text import has_hebrew_letters, has_latin_letters, strip_niqqud
from questgen.schemas import (
    PET_NAME_TOKEN,
    Character,
    ClozeQuestion,
    Episode,
    EpisodeQuizGeneration,
    EpisodeQuizzes,
    EpisodeReview,
    GenderedText,
    GenerationMetadata,
    Line,
    LineLocales,
    LineReview,
    LineSummaryGeneration,
    LocalizedLineText,
    LocalizedTitle,
    MultipleChoiceQuestion,
    Quiz,
    QuizReview,
    ReorderQuestion,
    Sentence,
    SentenceVariants,
    Target,
)
from questgen.store import read_json, write_json
from questgen.tasks.common import utc_timestamp
from questgen.tasks.quiz import quiz_source_digest

MIGRATION_MODEL = "legacy-migration"
MIGRATION_PROMPT_VERSION = "legacy-migration-v1"
MIGRATION_QUIZ_PROMPT_VERSION = "legacy-migration-quiz-v1"

# Legacy lines that are known to be incomplete and must not be imported.
KNOWN_INCOMPLETE_LINES = {
    "hungry_carrot": "incomplete notebook content; no complete runtime quest was found",
}

LEGACY_LOCALES = ("en", "he")
SENTENCE_KEY_RE = re.compile(r"^s[1-9][0-9]*$")
TOKEN_RE = re.compile(r"\S+")
WORD_RE = re.compile(r"[A-Za-z0-9']+")
PLACEHOLDER_TEXT = {"placeholder", "todo", "tbd"}

SENTENCE_PROMPT = {
    "en": "Which sentence belongs to this story?",
    "he": "איזה משפט שייך לסיפור הזה?",
}
REORDER_PROMPT = {
    "en": "Put the words in the correct order.",
    "he": "סדרו את המילים לפי הסדר הנכון.",
}


def _display_path(path: str | Path, base_dir: Path | None) -> str:
    candidate = Path(path)
    if base_dir is not None:
        try:
            return str(candidate.resolve().relative_to(base_dir.resolve()))
        except ValueError:
            pass
    return str(candidate)


@dataclass
class MigrationIssue:
    code: str
    message: str
    line_id: str | None = None
    episode_id: str | None = None
    path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.line_id is not None:
            payload["line_id"] = self.line_id
        if self.episode_id is not None:
            payload["episode_id"] = self.episode_id
        if self.path is not None:
            payload["path"] = self.path
        return payload


@dataclass
class LegacyLine:
    line_id: str
    locale_data: dict[str, dict[str, Any]] = field(default_factory=dict)
    source_files: list[str] = field(default_factory=list)
    pet_type_ids: set[int] = field(default_factory=set)
    generated_at: str = ""
    unlock_cost: int = 0
    theme: str = ""


@dataclass
class EpisodeMigration:
    legacy_episode_id: str
    episode_id: str
    sentence_count: int
    target_ids: list[int] = field(default_factory=list)
    unresolved_targets: list[dict[str, Any]] = field(default_factory=list)
    drafted_targets: list[dict[str, Any]] = field(default_factory=list)
    quiz_locales: list[str] = field(default_factory=list)
    warnings: list[MigrationIssue] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "legacy_episode_id": self.legacy_episode_id,
            "episode_id": self.episode_id,
            "sentence_count": self.sentence_count,
            "target_ids": self.target_ids,
            "unresolved_targets": self.unresolved_targets,
            "drafted_targets": self.drafted_targets,
            "quiz_locales": self.quiz_locales,
            "warnings": [issue.to_dict() for issue in self.warnings],
        }


@dataclass
class LineMigration:
    legacy_line_id: str
    line_id: str
    pet_type_id: int | None
    source_files: list[str]
    episodes: list[EpisodeMigration] = field(default_factory=list)
    warnings: list[MigrationIssue] = field(default_factory=list)
    written: bool = False
    skipped_reason: str | None = None

    def to_dict(self, *, base_dir: Path | None = None) -> dict[str, Any]:
        payload = {
            "legacy_line_id": self.legacy_line_id,
            "line_id": self.line_id,
            "pet_type_id": self.pet_type_id,
            "source_files": [_display_path(path, base_dir) for path in self.source_files],
            "episodes": [episode.to_dict() for episode in self.episodes],
            "warnings": [issue.to_dict() for issue in self.warnings],
            "written": self.written,
        }
        if self.skipped_reason is not None:
            payload["skipped_reason"] = self.skipped_reason
        return payload


@dataclass
class MigrationResult:
    quests_root: Path
    content_root: Path
    lines: list[LineMigration] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    archive_candidates: list[str] = field(default_factory=list)
    generated_at: str = ""
    base_dir: Path | None = None

    @property
    def unresolved_targets(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for line in self.lines:
            for episode in line.episodes:
                rows.extend(episode.unresolved_targets)
        return rows

    @property
    def drafted_targets(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for line in self.lines:
            for episode in line.episodes:
                rows.extend(episode.drafted_targets)
        return rows

    @property
    def written_lines(self) -> list[LineMigration]:
        return [line for line in self.lines if line.written]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "quests_root": _display_path(self.quests_root, self.base_dir),
            "content_root": _display_path(self.content_root, self.base_dir),
            "lines": [
                line.to_dict(base_dir=self.base_dir) for line in self.lines
            ],
            "skipped": self.skipped,
            "archive_candidates": [
                _display_path(candidate, self.base_dir)
                for candidate in self.archive_candidates
            ],
            "unresolved_targets": self.unresolved_targets,
            "drafted_targets": self.drafted_targets,
        }

    def format_summary(self) -> str:
        rows = [
            f"Migrated {len(self.written_lines)} line(s) into {self.content_root}",
        ]
        for line in self.lines:
            status = "written" if line.written else "unchanged"
            if line.skipped_reason:
                status = f"skipped ({line.skipped_reason})"
            rows.append(
                f"  {line.legacy_line_id} -> {line.line_id}: "
                f"{len(line.episodes)} episode(s), {status}"
            )
            for warning in line.warnings:
                rows.append(f"    warning [{warning.code}] {warning.message}")
            for episode in line.episodes:
                for warning in episode.warnings:
                    rows.append(
                        f"    warning {episode.episode_id} "
                        f"[{warning.code}] {warning.message}"
                    )
        for skipped in self.skipped:
            rows.append(f"  skipped {skipped['line_id']}: {skipped['reason']}")
        if self.unresolved_targets:
            rows.append(f"Unresolved vocabulary targets: {len(self.unresolved_targets)}")
        if self.drafted_targets:
            rows.append(
                f"Draft vocabulary targets blocking publish: {len(self.drafted_targets)}"
            )
        if self.archive_candidates:
            rows.append("Archive after the new lines are republished:")
            for candidate in self.archive_candidates:
                rows.append(f"  {candidate}")
        return "\n".join(rows)


def normalize_form(value: str, language_code: str) -> str:
    """Normalize a surface form for lookup and draft creation."""
    text = unicodedata.normalize("NFC", str(value)).strip()
    if language_code == "he":
        text = strip_niqqud(text)
    else:
        text = text.lower()
    return re.sub(r"\s+", " ", text)


class VocabularyDatabase:
    """Resolve legacy surface forms and optionally create draft lemmas."""

    def __init__(self, path: str | Path | None, *, writable: bool = False) -> None:
        self.path = Path(path) if path is not None else None
        self.connection: sqlite3.Connection | None = None
        self._columns: dict[str, set[str]] = {}
        if self.path is None or not self.path.is_file():
            return
        if writable:
            self.connection = sqlite3.connect(self.path)
        else:
            uri = f"file:{self.path.as_posix()}?mode=ro"
            self.connection = sqlite3.connect(uri, uri=True)
        self.connection.row_factory = sqlite3.Row

    @property
    def available(self) -> bool:
        return self.connection is not None

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def commit(self) -> None:
        if self.connection is not None:
            self.connection.commit()

    def rollback(self) -> None:
        if self.connection is not None:
            self.connection.rollback()

    def _table_columns(self, table: str) -> set[str]:
        if self.connection is None:
            return set()
        if table not in self._columns:
            rows = self.connection.execute(f"PRAGMA table_info({table})").fetchall()
            self._columns[table] = {str(row["name"]) for row in rows}
        return self._columns[table]

    def find_sense_id(self, value: str, language_code: str) -> int | None:
        """Return the first non-archived sense whose form matches ``value``."""
        if self.connection is None or not value.strip():
            return None
        target = normalize_form(value, language_code)
        if not target:
            return None
        columns = self._table_columns("lemma")
        state_guard = (
            "AND COALESCE(l.state, 'published') != 'archived'"
            if "state" in columns
            else ""
        )
        rows = self.connection.execute(
            f"""
            SELECT s.id AS sense_id, lf.value AS value
            FROM lemma_form lf
            JOIN lemma l ON l.id = lf.lemma_id
            JOIN languages lang ON lang.id = l.language_id
            JOIN sense s ON s.lemma_id = l.id
            WHERE lang.charcode = ?
              {state_guard}
            ORDER BY lf.id ASC
            """,
            (language_code,),
        ).fetchall()
        for row in rows:
            if normalize_form(str(row["value"]), language_code) == target:
                return int(row["sense_id"])
        return None

    def sense_exists(self, sense_id: int) -> bool:
        if self.connection is None:
            return False
        row = self.connection.execute(
            "SELECT 1 FROM sense WHERE id = ? LIMIT 1", (int(sense_id),)
        ).fetchone()
        return row is not None

    def sense_state(self, sense_id: int) -> str | None:
        if self.connection is None:
            return None
        state_column = (
            "COALESCE(l.state, 'published')"
            if "state" in self._table_columns("lemma")
            else "'published'"
        )
        row = self.connection.execute(
            f"""
            SELECT {state_column} AS state
            FROM sense s
            JOIN lemma l ON l.id = s.lemma_id
            WHERE s.id = ?
            LIMIT 1
            """,
            (int(sense_id),),
        ).fetchone()
        return str(row["state"]) if row is not None else None

    def forms_for_sense(self, sense_id: int) -> list[tuple[str, str]]:
        """Return ``(language_code, value)`` pairs attached to a sense."""
        if self.connection is None:
            return []
        rows = self.connection.execute(
            """
            SELECT lang.charcode AS charcode, lf.value AS value
            FROM sense s
            JOIN lemma l ON l.id = s.lemma_id
            JOIN languages lang ON lang.id = l.language_id
            JOIN lemma_form lf ON lf.lemma_id = l.id
            WHERE s.id = ?
            """,
            (int(sense_id),),
        ).fetchall()
        return [
            (str(row["charcode"]), str(row["value"]))
            for row in rows
            if row["charcode"] and row["value"]
        ]

    def translation_partner(self, sense_id: int, language_code: str) -> int | None:
        """Find a sense in ``language_code`` linked to ``sense_id``."""
        if self.connection is None:
            return None
        rows = self.connection.execute(
            """
            SELECT source_sense_id AS source_id, target_sense_id AS target_id
            FROM sense_translation
            WHERE source_sense_id = ? OR target_sense_id = ?
            """,
            (int(sense_id), int(sense_id)),
        ).fetchall()
        lemma_state = (
            "AND COALESCE(l.state, 'published') != 'archived'"
            if "state" in self._table_columns("lemma")
            else ""
        )
        for row in rows:
            candidate = (
                row["target_id"] if int(row["source_id"]) == int(sense_id) else row["source_id"]
            )
            found = self.connection.execute(
                f"""
                SELECT 1
                FROM sense s
                JOIN lemma l ON l.id = s.lemma_id
                JOIN languages lang ON lang.id = l.language_id
                WHERE s.id = ? AND lang.charcode = ? {lemma_state}
                LIMIT 1
                """,
                (int(candidate), language_code),
            ).fetchone()
            if found is not None:
                return int(candidate)
        return None

    def create_draft(self, value: str, language_code: str) -> int | None:
        """Create a draft lemma/form/sense for an unresolved target."""
        if self.connection is None or not value.strip():
            return None
        normalized = normalize_form(value, language_code)
        if not normalized:
            return None
        existing = self.find_sense_id(normalized, language_code)
        if existing is not None:
            return existing

        language = self.connection.execute(
            "SELECT id FROM languages WHERE charcode = ? LIMIT 1",
            (language_code,),
        ).fetchone()
        if language is None:
            return None
        language_id = int(language["id"])
        lemma_id = self._existing_lemma_id(language_id, normalized, language_code)
        if lemma_id is None:
            lemma_id = self._insert_lemma(language_id)
        self._insert_form(lemma_id, language_id, normalized, language_code)
        return self._insert_sense(lemma_id)

    def _existing_lemma_id(
        self,
        language_id: int,
        value: str,
        language_code: str,
    ) -> int | None:
        if self.connection is None:
            return None
        state_guard = (
            "AND COALESCE(l.state, 'published') != 'archived'"
            if "state" in self._table_columns("lemma")
            else ""
        )
        rows = self.connection.execute(
            f"""
            SELECT l.id AS lemma_id, lf.value AS value
            FROM lemma_form lf
            JOIN lemma l ON l.id = lf.lemma_id
            WHERE l.language_id = ?
              {state_guard}
            ORDER BY lf.id ASC
            """,
            (language_id,),
        ).fetchall()
        for row in rows:
            if normalize_form(str(row["value"]), language_code) == value:
                return int(row["lemma_id"])
        return None

    def _insert_lemma(self, language_id: int) -> int:
        assert self.connection is not None
        columns = self._table_columns("lemma")
        payload: dict[str, Any] = {"language_id": language_id}
        if "pos_id" in columns:
            payload["pos_id"] = self._noun_pos_id()
        if "state" in columns:
            payload["state"] = "draft"
        names = ", ".join(payload)
        placeholders = ", ".join("?" for _ in payload)
        cursor = self.connection.execute(
            f"INSERT INTO lemma ({names}) VALUES ({placeholders})",
            tuple(payload.values()),
        )
        return int(cursor.lastrowid)

    def _noun_pos_id(self) -> int | None:
        assert self.connection is not None
        if "word_type" not in {
            str(row["name"])
            for row in self.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }:
            return None
        row = self.connection.execute(
            "SELECT id FROM word_type WHERE lower(type) = 'noun' LIMIT 1"
        ).fetchone()
        return int(row["id"]) if row is not None else None

    def _insert_form(
        self,
        lemma_id: int,
        language_id: int,
        value: str,
        language_code: str,
    ) -> None:
        assert self.connection is not None
        columns = self._table_columns("lemma_form")
        payload: dict[str, Any] = {"lemma_id": lemma_id, "value": value}
        if "language_id" in columns:
            payload["language_id"] = language_id
        if "form_type" in columns:
            payload["form_type"] = "surface"
        if "script" in columns:
            payload["script"] = "Hebr" if language_code == "he" else "Latn"
        if "search_key" in columns:
            payload["search_key"] = value.lower()
        if "is_primary" in columns:
            payload["is_primary"] = 1
        names = ", ".join(payload)
        placeholders = ", ".join("?" for _ in payload)
        self.connection.execute(
            f"INSERT INTO lemma_form ({names}) VALUES ({placeholders})",
            tuple(payload.values()),
        )

    def _insert_sense(self, lemma_id: int) -> int:
        assert self.connection is not None
        columns = self._table_columns("sense")
        payload: dict[str, Any] = {"lemma_id": lemma_id}
        if "part_of_speech" in columns:
            payload["part_of_speech"] = self._noun_pos_id()
        if "is_primary" in columns:
            payload["is_primary"] = 1
        names = ", ".join(payload)
        placeholders = ", ".join("?" for _ in payload)
        cursor = self.connection.execute(
            f"INSERT INTO sense ({names}) VALUES ({placeholders})",
            tuple(payload.values()),
        )
        return int(cursor.lastrowid)


def dash_case(value: str) -> str:
    """Convert a legacy snake_case identifier into authoring dash-case."""
    normalized = re.sub(r"[^a-z0-9]+", "-", str(value).strip().lower()).strip("-")
    return normalized or "line"


def _unique_id(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def discover_legacy_lines(
    quests_root: Path,
) -> tuple[dict[str, LegacyLine], list[dict[str, Any]]]:
    """Discover combined and per-locale legacy quest files."""
    lines: dict[str, LegacyLine] = {}
    skipped: list[dict[str, Any]] = []

    if not quests_root.is_dir():
        return lines, skipped

    for path in sorted(quests_root.rglob("*.json")):
        try:
            data = read_json(path)
        except Exception as exc:  # noqa: BLE001 - report and continue
            skipped.append(
                {"line_id": path.stem, "path": str(path), "reason": f"invalid JSON: {exc}"}
            )
            continue
        if not isinstance(data, dict):
            skipped.append(
                {"line_id": path.stem, "path": str(path), "reason": "not a JSON object"}
            )
            continue
        if "episode_id" in data:
            # Nested per-episode assets are not lines of their own.
            continue

        episodes = data.get("episodes")
        locales = data.get("locales")
        if not isinstance(episodes, list) or not episodes:
            if not isinstance(locales, dict):
                skipped.append(
                    {
                        "line_id": data.get("quest_line_id")
                        or data.get("quest_id")
                        or path.stem,
                        "path": str(path),
                        "reason": "no episodes",
                    }
                )
                continue

        line_id = data.get("quest_line_id") or data.get("quest_id")
        if not isinstance(line_id, str) or not line_id.strip():
            skipped.append(
                {"line_id": path.stem, "path": str(path), "reason": "missing quest_line_id"}
            )
            continue

        line = lines.setdefault(str(line_id), LegacyLine(line_id=str(line_id)))
        line.source_files.append(str(path))
        meta = data.get("meta")
        if not line.generated_at and isinstance(meta, dict):
            generated_at = meta.get("generated_at")
            if isinstance(generated_at, str):
                line.generated_at = generated_at
        root_unlock_cost = data.get("unlock_cost")
        if isinstance(root_unlock_cost, int) and not isinstance(root_unlock_cost, bool):
            line.unlock_cost = max(0, root_unlock_cost)
        root_theme = data.get("theme")
        if not line.theme and isinstance(root_theme, str):
            line.theme = root_theme
        pet_ids = data.get("allowed_pet_type_ids") or []
        if isinstance(pet_ids, list):
            line.pet_type_ids.update(int(value) for value in pet_ids if isinstance(value, int))

        if isinstance(locales, dict):
            for code, locale_data in locales.items():
                if code in LEGACY_LOCALES and isinstance(locale_data, dict):
                    line.locale_data.setdefault(str(code), locale_data)
                elif isinstance(locale_data, dict):
                    skipped.append(
                        {
                            "line_id": str(line_id),
                            "path": str(path),
                            "reason": f"unsupported locale {code!r}",
                        }
                    )
            continue

        locale = data.get("locale")
        if locale not in LEGACY_LOCALES:
            skipped.append(
                {
                    "line_id": str(line_id),
                    "path": str(path),
                    "reason": f"unsupported or missing locale {locale!r}",
                }
            )
            continue
        line.locale_data.setdefault(str(locale), data)

    return lines, skipped


def migrate_legacy_lines(
    config: Config,
    *,
    quests_root: Path | None = None,
    content_root: Path | None = None,
    db_path: str | Path | None = None,
    force: bool = False,
    dry_run: bool = False,
    generate_quizzes: bool = True,
    create_vocabulary_drafts: bool = False,
    generated_at: str | None = None,
) -> MigrationResult:
    """Import every discoverable legacy line into ``content/``."""
    quests_dir = (
        Path(quests_root).expanduser().resolve()
        if quests_root is not None
        else config.resolve(config.paths.quests)
    )
    content_dir = (
        Path(content_root).expanduser().resolve() / QUEST_LINES_DIR_NAME
        if content_root is not None
        else quest_lines_root(config)
    )
    database_path = (
        Path(db_path).expanduser()
        if db_path is not None
        else config.resolve(config.paths.db)
    )
    result = MigrationResult(
        quests_root=quests_dir,
        content_root=content_dir,
        generated_at=generated_at or utc_timestamp(),
        base_dir=config.root,
    )
    lines, skipped = discover_legacy_lines(quests_dir)
    result.skipped.extend(skipped)
    result.archive_candidates = _archive_candidates(quests_dir)

    for line_id, reason in KNOWN_INCOMPLETE_LINES.items():
        if line_id not in lines:
            result.skipped.append(
                {"line_id": line_id, "path": None, "reason": reason}
            )

    vocabulary = VocabularyDatabase(
        database_path,
        writable=create_vocabulary_drafts and not dry_run,
    )
    try:
        for legacy in lines.values():
            result.lines.append(
                _migrate_line(
                    legacy,
                    content_dir=content_dir,
                    vocabulary=vocabulary,
                    force=force,
                    dry_run=dry_run,
                    generate_quizzes=generate_quizzes,
                    create_vocabulary_drafts=create_vocabulary_drafts,
                    generated_at=result.generated_at,
                )
            )
        if create_vocabulary_drafts and not dry_run:
            vocabulary.commit()
    except Exception:
        if create_vocabulary_drafts and not dry_run:
            vocabulary.rollback()
        raise
    finally:
        vocabulary.close()

    return result


def _archive_candidates(quests_dir: Path) -> list[str]:
    candidates = [quests_dir / "en", quests_dir / "he"]
    repository_root = quests_dir.parent
    candidates.append(repository_root / "notebooks" / "quests")
    return [str(path) for path in candidates if path.exists()]


def _migrate_line(
    legacy: LegacyLine,
    *,
    content_dir: Path,
    vocabulary: VocabularyDatabase,
    force: bool,
    dry_run: bool,
    generate_quizzes: bool,
    create_vocabulary_drafts: bool,
    generated_at: str,
) -> LineMigration:
    line_id = dash_case(legacy.line_id)
    migration = LineMigration(
        legacy_line_id=legacy.line_id,
        line_id=line_id,
        pet_type_id=sorted(legacy.pet_type_ids)[0] if legacy.pet_type_ids else None,
        source_files=legacy.source_files,
    )

    if migration.pet_type_id is None:
        migration.skipped_reason = "missing allowed_pet_type_ids"
        return migration
    if len(legacy.pet_type_ids) > 1:
        migration.warnings.append(
            MigrationIssue(
                "multiple_pet_types",
                "legacy line allows multiple pet types; using the first one",
                line_id=line_id,
            )
        )

    locale_data = legacy.locale_data
    if not locale_data.get("en", {}).get("episodes"):
        migration.skipped_reason = "no English episodes"
        return migration

    line_dir = Path(content_dir) / line_id
    if line_dir.exists() and not force and not dry_run:
        migration.skipped_reason = "content already exists (use --force to overwrite)"
        return migration

    episode_order, merged_episodes = _merge_episode_order(locale_data, migration)
    if not episode_order:
        migration.skipped_reason = "no usable episodes"
        return migration

    used_episode_ids: set[str] = set()
    episodes: dict[str, Episode] = {}
    for legacy_episode_id in episode_order:
        authoring_id = _unique_id(dash_case(legacy_episode_id), used_episode_ids)
        merged = merged_episodes[legacy_episode_id]
        if not merged.get("en", {}).get("story_sentences"):
            migration.warnings.append(
                MigrationIssue(
                    "english_episode_missing",
                    f"episode {legacy_episode_id!r} has no English sentences and was skipped",
                    line_id=line_id,
                )
            )
            continue
        episode, episode_report = _build_episode(
            legacy_episode_id,
            authoring_id,
            merged,
            vocabulary=vocabulary,
            generate_quizzes=generate_quizzes,
            create_vocabulary_drafts=create_vocabulary_drafts and not dry_run,
            generated_at=legacy.generated_at or generated_at,
        )
        episodes[authoring_id] = episode
        migration.episodes.append(episode_report)

    if not episodes:
        migration.skipped_reason = "no usable episodes"
        return migration

    line = _build_line(
        legacy,
        line_id,
        episode_order=list(episodes),
        locale_data=locale_data,
        generated_at=legacy.generated_at or generated_at,
    )

    if dry_run:
        migration.written = False
        return migration

    episodes_dir = line_dir / EPISODES_DIR_NAME
    if force and episodes_dir.is_dir():
        for stale_path in episodes_dir.glob("*.json"):
            if stale_path.stem not in episodes:
                stale_path.unlink()
    for episode_id, episode in episodes.items():
        save_episode(episode, episode_path(line_dir, episode_id))
    save_line(line, line_path(line_dir))
    migration.written = True
    return migration


def _merge_episode_order(
    locale_data: Mapping[str, Mapping[str, Any]],
    migration: LineMigration,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    order: list[str] = []
    merged: dict[str, dict[str, Any]] = {}
    for locale in LEGACY_LOCALES:
        data = locale_data.get(locale, {})
        for episode in data.get("episodes", []):
            if not isinstance(episode, dict):
                continue
            legacy_id = episode.get("episode_id")
            if not isinstance(legacy_id, str) or not legacy_id.strip():
                migration.warnings.append(
                    MigrationIssue(
                        "missing_episode_id",
                        f"an episode in {locale} has no episode_id and was skipped",
                        line_id=migration.line_id,
                    )
                )
                continue
            if legacy_id not in merged:
                merged[legacy_id] = {}
                order.append(legacy_id)
            merged[legacy_id][locale] = episode
    return order, merged


def _build_line(
    legacy: LegacyLine,
    line_id: str,
    *,
    episode_order: Sequence[str],
    locale_data: Mapping[str, Mapping[str, Any]],
    generated_at: str,
) -> Line:
    en_data = locale_data.get("en", {})
    he_data = locale_data.get("he", {})
    en_title = _text(en_data.get("title"))
    he_title = _text(he_data.get("title"))
    en_summary = _text(en_data.get("summary"))
    he_summary = _text(he_data.get("summary"))
    theme = _text(en_data.get("theme") or he_data.get("theme") or legacy.theme)
    unlock_cost = en_data.get(
        "unlock_cost", he_data.get("unlock_cost", legacy.unlock_cost)
    )
    if not isinstance(unlock_cost, int) or isinstance(unlock_cost, bool):
        unlock_cost = 0

    return Line(
        quest_line_id=line_id,
        pet_type_id=int(legacy.pet_type_ids and sorted(legacy.pet_type_ids)[0] or 1),
        theme=theme,
        episode_order=list(episode_order),
        locales=LineLocales(
            en=LocalizedLineText(title=en_title, summary=en_summary),
            he=LocalizedLineText(title=he_title, summary=he_summary),
        ),
        review=LineReview(
            summary=_summary_status(en_summary, he_summary),
            publish="draft",
        ),
        unlock_cost=max(0, unlock_cost),
        generation=GenerationMetadata(
            model=MIGRATION_MODEL,
            prompt_version=MIGRATION_PROMPT_VERSION,
            generated_at=generated_at,
        ),
        summary_generation=LineSummaryGeneration(
            en=_migration_metadata(generated_at) if en_summary else None,
            he=_migration_metadata(generated_at) if he_summary else None,
        ),
    )


def _migration_metadata(generated_at: str) -> GenerationMetadata:
    return GenerationMetadata(
        model=MIGRATION_MODEL,
        prompt_version=MIGRATION_PROMPT_VERSION,
        generated_at=generated_at,
    )


def _build_episode(
    legacy_episode_id: str,
    episode_id: str,
    locale_episodes: Mapping[str, Mapping[str, Any]],
    *,
    vocabulary: VocabularyDatabase,
    generate_quizzes: bool,
    create_vocabulary_drafts: bool,
    generated_at: str,
) -> tuple[Episode, EpisodeMigration]:
    en_episode = locale_episodes.get("en", {})
    he_episode = locale_episodes.get("he", {})
    report = EpisodeMigration(
        legacy_episode_id=legacy_episode_id,
        episode_id=episode_id,
        sentence_count=0,
    )

    sentences, hebrew_coverage = _build_sentences(episode_id, en_episode, he_episode, report)
    report.sentence_count = len(sentences)
    targets = _build_targets(
        episode_id,
        en_episode,
        he_episode,
        vocabulary=vocabulary,
        create_drafts=create_vocabulary_drafts,
        report=report,
    )

    english_review = "reviewed" if sentences else "draft"
    if hebrew_coverage == "full":
        hebrew_review = "reviewed"
    elif hebrew_coverage == "partial":
        hebrew_review = "stale"
    else:
        hebrew_review = "not_started"

    quizzes = EpisodeQuizzes()
    quiz_generation = EpisodeQuizGeneration()
    quiz_review = QuizReview()

    if generate_quizzes:
        if any(sentence.variants.en.male.strip() for sentence in sentences):
            quiz, metadata = _build_quiz(episode_id, sentences, "en", report, generated_at)
            if quiz.questions:
                quizzes.en = quiz
                quiz_generation.en = metadata
                quiz_review.en = "generated"
                report.quiz_locales.append("en")
        if any(_hebrew_text(sentence) for sentence in sentences):
            quiz, metadata = _build_quiz(episode_id, sentences, "he", report, generated_at)
            if quiz.questions:
                quizzes.he = quiz
                quiz_generation.he = metadata
                quiz_review.he = "generated"
                report.quiz_locales.append("he")

    episode = Episode(
        episode_id=episode_id,
        title=LocalizedTitle(
            en=_text(en_episode.get("title")),
            he=_text(he_episode.get("title")),
        ),
        storyline_en=_storyline(sentences),
        characters=[Character(name=PET_NAME_TOKEN, role="pet")],
        targets=targets,
        sentences=sentences,
        quizzes=quizzes,
        review=EpisodeReview(
            english=english_review,
            hebrew=hebrew_review,
            quiz=quiz_review,
        ),
        generation=GenerationMetadata(
            model=MIGRATION_MODEL,
            prompt_version=MIGRATION_PROMPT_VERSION,
            generated_at=generated_at,
        ),
        hebrew_generation=_migration_metadata(generated_at)
        if hebrew_coverage != "none"
        else None,
        quiz_generation=quiz_generation
        if quiz_generation.en is not None or quiz_generation.he is not None
        else None,
    )

    # Store the exact story digest so a later edit marks the draft quiz stale.
    for locale in ("en", "he"):
        metadata = getattr(episode.quiz_generation, locale, None)
        if metadata is not None:
            metadata.source_digest = quiz_source_digest(episode, locale)

    return episode, report


def _build_sentences(
    episode_id: str,
    en_episode: Mapping[str, Any],
    he_episode: Mapping[str, Any],
    report: EpisodeMigration,
) -> tuple[list[Sentence], str]:
    en_sentences = en_episode.get("story_sentences") or []
    he_sentences = he_episode.get("story_sentences") or []
    if len(he_sentences) > len(en_sentences):
        report.warnings.append(
            MigrationIssue(
                "orphan_hebrew_sentences",
                f"{len(he_sentences) - len(en_sentences)} Hebrew sentence(s) have no "
                "English counterpart and were dropped",
                episode_id=episode_id,
            )
        )

    used_keys: set[str] = set()
    rows: list[Sentence] = []
    hebrew_count = 0
    for index, en_sentence in enumerate(en_sentences):
        he_sentence = he_sentences[index] if index < len(he_sentences) else None
        key = _sentence_key(index, en_sentence, he_sentence, used_keys, report, episode_id)
        en_variants = _sentence_variants(episode_id, key, en_sentence, "en", report)
        he_variants = None
        if he_sentence is not None:
            he_variants = _sentence_variants(episode_id, key, he_sentence, "he", report)
            if he_variants.male.strip() or he_variants.female.strip():
                hebrew_count += 1
            else:
                he_variants = None
        rows.append(
            Sentence(
                key=key,
                variants=SentenceVariants(en=en_variants, he=he_variants),
                hebrew_stale=False,
            )
        )

    if not he_sentences:
        coverage = "none"
    elif hebrew_count == len(rows):
        coverage = "full"
    else:
        coverage = "partial"
        report.warnings.append(
            MigrationIssue(
                "hebrew_incomplete",
                f"{len(rows) - hebrew_count} sentence(s) have no Hebrew variant",
                episode_id=episode_id,
            )
        )
    return rows, coverage


def _sentence_key(
    index: int,
    en_sentence: Any,
    he_sentence: Any,
    used_keys: set[str],
    report: EpisodeMigration,
    episode_id: str,
) -> str:
    en_id = en_sentence.get("id") if isinstance(en_sentence, dict) else None
    he_id = he_sentence.get("id") if isinstance(he_sentence, dict) else None
    if en_id and he_id and en_id != he_id:
        report.warnings.append(
            MigrationIssue(
                "sentence_id_mismatch",
                f"English id {en_id!r} does not match Hebrew id {he_id!r} at index {index + 1}",
                episode_id=episode_id,
            )
        )
    candidate = en_id or he_id
    if not isinstance(candidate, str) or not SENTENCE_KEY_RE.fullmatch(candidate):
        candidate = f"s{index + 1}"
        report.warnings.append(
            MigrationIssue(
                "sentence_key_renumbered",
                f"sentence at index {index + 1} was assigned key {candidate}",
                episode_id=episode_id,
            )
        )
    if candidate in used_keys:
        original = candidate
        candidate = f"s{index + 1}"
        while candidate in used_keys:
            candidate = f"s{len(used_keys) + 1}"
        report.warnings.append(
            MigrationIssue(
                "duplicate_sentence_key",
                f"duplicate sentence key {original!r}; using {candidate}",
                episode_id=episode_id,
            )
        )
    used_keys.add(candidate)
    return candidate


def _sentence_variants(
    episode_id: str,
    key: str,
    sentence: Any,
    locale: str,
    report: EpisodeMigration,
) -> GenderedText:
    if isinstance(sentence, str):
        report.warnings.append(
            MigrationIssue(
                "plain_sentence",
                f"sentence {key} is a plain string; using it for both genders",
                episode_id=episode_id,
            )
        )
        return GenderedText(male=sentence, female=sentence)
    if not isinstance(sentence, dict):
        return GenderedText(male="", female="")

    neutral = _text(sentence.get("neutral"))
    male = _text(sentence.get("male"))
    female = _text(sentence.get("female"))
    if neutral and not (male or female):
        report.warnings.append(
            MigrationIssue(
                "neutral_only_sentence",
                f"sentence {key} had only a neutral variant; copied to male and female",
                episode_id=episode_id,
            )
        )
    if not male and not female and not neutral:
        report.warnings.append(
            MigrationIssue(
                "empty_sentence",
                f"sentence {key} has no text in {locale}",
                episode_id=episode_id,
            )
        )
    if not male:
        male = neutral or female
    if not female:
        female = neutral or male
    return GenderedText(male=male, female=female)


def _storyline(sentences: Sequence[Sentence]) -> str:
    parts = [sentence.variants.en.male.strip() for sentence in sentences]
    return " ".join(part for part in parts if part)


def _hebrew_text(sentence: Sentence) -> bool:
    variants = sentence.variants.he
    return variants is not None and bool(variants.male.strip() or variants.female.strip())


def _build_targets(
    episode_id: str,
    en_episode: Mapping[str, Any],
    he_episode: Mapping[str, Any],
    *,
    vocabulary: VocabularyDatabase,
    create_drafts: bool,
    report: EpisodeMigration,
) -> list[Target]:
    explicit_ids: list[int] = []
    for source in (en_episode, he_episode):
        raw_ids = source.get("vocabulary_target_ids")
        if isinstance(raw_ids, list):
            explicit_ids.extend(
                int(value)
                for value in raw_ids
                if isinstance(value, int) and not isinstance(value, bool)
            )

    resolved: list[int] = list(dict.fromkeys(explicit_ids))
    covered_forms: set[tuple[str, str]] = set()
    for sense_id in resolved:
        for code, value in vocabulary.forms_for_sense(sense_id):
            covered_forms.add((code, normalize_form(value, code)))

    he_forms = _surface_targets(he_episode)
    en_forms = _surface_targets(en_episode)
    # The vocabulary is Hebrew-anchored, so prefer Hebrew surface forms.
    forms = [(form, "he") for form in he_forms] or [(form, "en") for form in en_forms]
    created_senses: set[int] = set()

    for value, language in forms:
        key = (language, normalize_form(value, language))
        if key in covered_forms:
            continue
        sense_id = vocabulary.find_sense_id(value, language)
        if sense_id is not None and language == "en":
            partner = vocabulary.translation_partner(sense_id, "he")
            if partner is not None:
                sense_id = partner
        if sense_id is None:
            drafted = False
            if create_drafts:
                draft_id = vocabulary.create_draft(value, language)
                if draft_id is not None:
                    sense_id = draft_id
                    drafted = True
                    created_senses.add(draft_id)
            if sense_id is None:
                report.unresolved_targets.append(
                    {
                        "episode_id": episode_id,
                        "value": value,
                        "language": language,
                        "drafted": drafted,
                    }
                )
                continue
        if sense_id not in resolved:
            resolved.append(sense_id)
            for code, form in vocabulary.forms_for_sense(sense_id):
                covered_forms.add((code, normalize_form(form, code)))

    for sense_id in explicit_ids:
        if not vocabulary.sense_exists(sense_id):
            report.warnings.append(
                MigrationIssue(
                    "missing_sense_id",
                    f"legacy target sense {sense_id} is not in the vocabulary database",
                    episode_id=episode_id,
                )
            )

    for sense_id in resolved:
        state = vocabulary.sense_state(sense_id)
        if state is None or state == "published":
            continue
        surface = vocabulary.forms_for_sense(sense_id)
        language, value = surface[0] if surface else ("", "")
        report.drafted_targets.append(
            {
                "episode_id": episode_id,
                "value": value,
                "language": language,
                "sense_id": sense_id,
                "state": state,
                "created": sense_id in created_senses,
            }
        )

    report.target_ids = list(resolved)
    return [Target(sense_id=sense_id, sentence_key=None) for sense_id in resolved]


def _surface_targets(episode: Mapping[str, Any]) -> list[str]:
    values = episode.get("vocabulary_targets")
    if not isinstance(values, list):
        return []
    return [
        value.strip()
        for value in values
        if isinstance(value, str) and value.strip()
    ]


def _build_quiz(
    episode_id: str,
    sentences: Sequence[Sentence],
    locale: str,
    report: EpisodeMigration,
    generated_at: str,
) -> tuple[Quiz, GenerationMetadata]:
    texts = _locale_texts(sentences, locale)
    questions: list[Any] = []

    if len(texts) >= 2:
        answer_text = texts[0][1]
        options: list[str] = []
        for _, text in texts[:3]:
            if text not in options:
                options.append(text)
        if len(options) >= 2 and answer_text in options:
            questions.append(
                MultipleChoiceQuestion(
                    type="multiple_choice",
                    sentence_id=texts[0][0],
                    prompt=SENTENCE_PROMPT[locale],
                    options=options,
                    answer=answer_text,
                )
            )

    cloze = _build_cloze(sentences, locale)
    if cloze is not None:
        questions.append(cloze)

    reorder = _build_reorder(sentences, locale)
    if reorder is not None:
        questions.append(reorder)

    if not questions:
        report.warnings.append(
            MigrationIssue(
                "quiz_not_generated",
                f"not enough story text to generate a {locale} quiz",
                episode_id=episode_id,
            )
        )

    quiz = Quiz(questions=questions, sentence_building_steps=min(3, len(texts)))
    metadata = GenerationMetadata(
        model=MIGRATION_MODEL,
        prompt_version=MIGRATION_QUIZ_PROMPT_VERSION,
        generated_at=generated_at,
    )
    return quiz, metadata


def _locale_texts(sentences: Sequence[Sentence], locale: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for sentence in sentences:
        variants = sentence.variants.he if locale == "he" else sentence.variants.en
        if variants is None:
            continue
        male = variants.male.strip()
        if not male:
            continue
        rows.append((sentence.key, male))
    return rows


def _build_cloze(sentences: Sequence[Sentence], locale: str) -> ClozeQuestion | None:
    for sentence in sentences:
        variants = sentence.variants.he if locale == "he" else sentence.variants.en
        if variants is None:
            continue
        male = variants.male
        female = variants.female
        if not male.strip() or not female.strip():
            continue
        candidate = _cloze_candidate(male, female, locale)
        if candidate is None:
            continue
        male_prompt = _replace_first(male, candidate, "_____")
        female_prompt = _replace_first(female, candidate, "_____")
        if male_prompt == male or female_prompt == female:
            continue
        return ClozeQuestion(
            type="cloze",
            sentence_id=sentence.key,
            prompt=GenderedText(male=male_prompt, female=female_prompt),
            answer=candidate,
        )
    return None


def _cloze_candidate(male: str, female: str, locale: str) -> str | None:
    if locale == "he":
        tokens = [token for token in TOKEN_RE.findall(male) if PET_NAME_TOKEN not in token]
        for token in sorted(tokens, key=len, reverse=True):
            cleaned = token.strip(".,!?:;\"'()[]{}")
            if len(cleaned) < 2:
                continue
            if cleaned in female:
                return cleaned
        return None
    words = [word for word in WORD_RE.findall(male) if word.lower() not in {"pet"}]
    for word in sorted(words, key=len, reverse=True):
        if len(word) < 3:
            continue
        if re.search(rf"\b{re.escape(word)}\b", female, re.IGNORECASE):
            return word
    return None


def _replace_first(text: str, value: str, replacement: str) -> str:
    pattern = re.compile(re.escape(value))
    return pattern.sub(replacement, text, count=1)


def _build_reorder(
    sentences: Sequence[Sentence], locale: str
) -> ReorderQuestion | None:
    for sentence in sentences:
        variants = sentence.variants.he if locale == "he" else sentence.variants.en
        if variants is None:
            continue
        tokens = TOKEN_RE.findall(variants.male)
        if not 3 <= len(tokens) <= 6:
            continue
        if len(set(tokens)) != len(tokens):
            continue
        if locale == "en" and any(has_hebrew_letters(token) for token in tokens):
            continue
        if locale == "he" and any(has_latin_letters(token) for token in tokens):
            continue
        shuffled = tokens[1:] + tokens[:1]
        correct_order = [tokens.index(token) + 1 for token in shuffled]
        return ReorderQuestion(
            type="reorder",
            sentence_id=sentence.key,
            prompt=REORDER_PROMPT[locale],
            items=shuffled,
            correct_order=correct_order,
        )
    return None


def _summary_status(english: str, hebrew: str) -> str:
    if not english.strip() or not hebrew.strip():
        return "missing"
    if (
        has_latin_letters(hebrew)
        or has_hebrew_letters(english)
        or hebrew.strip().lower() in PLACEHOLDER_TEXT
        or english.strip().lower() in PLACEHOLDER_TEXT
    ):
        return "stale"
    return "generated"


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\r\n", "\n").strip()


def write_migration_report(path: Path, result: MigrationResult) -> Path:
    write_json(path, result.to_dict())
    return path


__all__ = [
    "KNOWN_INCOMPLETE_LINES",
    "LEGACY_LOCALES",
    "EpisodeMigration",
    "LegacyLine",
    "LineMigration",
    "MigrationIssue",
    "MigrationResult",
    "VocabularyDatabase",
    "dash_case",
    "discover_legacy_lines",
    "migrate_legacy_lines",
    "normalize_form",
    "write_migration_report",
]
