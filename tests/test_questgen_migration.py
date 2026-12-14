"""Tests for importing legacy runtime quests into authoring content."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from click.testing import CliRunner

from questgen.cli import cli
from questgen.config import load_config
from questgen.content import load_bundle
from questgen.migration import (
    KNOWN_INCOMPLETE_LINES,
    discover_legacy_lines,
    migrate_legacy_lines,
)
from questgen.validate import validate_line_directory
from tests.questgen_vocab_support import create_vocabulary_db

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATED_AT = "2026-12-11T00:00:00Z"


def _sentence(index: int, english: str, hebrew: str, neutral: str | None = None) -> dict:
    return {
        "id": f"s{index}",
        "male": english,
        "female": english,
        "neutral": neutral or english,
        "_hebrew": hebrew,
    }


def _locale_sentences(rows: list[dict], locale: str) -> list[dict]:
    return [
        {
            "id": row["id"],
            "male": row["_hebrew"] if locale == "he" else row["male"],
            "female": row["_hebrew"] if locale == "he" else row["female"],
            "neutral": row["_hebrew"] if locale == "he" else row["neutral"],
        }
        for row in rows
    ]


def _legacy_quiz(sentinel: str) -> dict:
    return {
        "questions": [
            {
                "type": "cloze",
                "prompt": {"male": "Legacy ____.", "female": "Legacy ____."},
                "answer": sentinel,
                "sentence_id": "s1",
            }
        ]
    }


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def write_legacy_quests(quests: Path) -> None:
    """Write a combined legacy line plus a partial per-locale line."""
    rows = [
        _sentence(1, "{{pet_name}} liked the garden.", "{{pet_name}} אהב את הגן."),
        _sentence(2, "He planted a seed.", "הוא שתל זרע."),
        _sentence(3, "She pulled a carrot.", "היא הוציאה גזר."),
    ]
    combined = {
        "meta": {
            "schema_version": "2.0.0",
            "generator": "quest_pipeline_v1",
            "generated_at": "2026-05-21T03:46:25Z",
        },
        "quest_id": "garden_adventure",
        "quest_line_id": "garden_adventure",
        "unlock_cost": 50,
        "allowed_pet_type_ids": [10],
        "locales": {
            "en": {
                "locale": "en",
                "theme": "vegetables",
                "title": "Faun's Gardening Day",
                "summary": "A faun plants a seed and grows a carrot.",
                "episodes": [
                    {
                        "episode_id": "garden_adventure_ep1",
                        "title": "The Empty Basket",
                        "story_sentences": _locale_sentences(rows, "en"),
                        "vocabulary_targets": ["garden", "seed", "carrot"],
                        "vocabulary_target_ids": [140],
                        "quiz": _legacy_quiz("LEGACY-GARDEN"),
                    }
                ],
            },
            "he": {
                "locale": "he",
                "theme": "vegetables",
                "title": "יום הגינון של פאון",
                "summary": "Faun has a strong רָעָב (hunger) for a carrot.",
                "episodes": [
                    {
                        "episode_id": "garden_adventure_ep1",
                        "title": "הסל הריק",
                        "story_sentences": _locale_sentences(rows, "he"),
                        "vocabulary_targets": ["גן", "זרע", "גזר"],
                        "quiz": _legacy_quiz("LEGACY-HEBREW"),
                    }
                ],
            },
        },
    }
    nested_dir = quests / "garden_adventure" / "garden_adventure_ep1"
    nested_dir.mkdir(parents=True)
    _write_json(
        nested_dir / "garden_adventure_ep1.json",
        {
            "quest_line_id": "garden_adventure",
            "episode_id": "garden_adventure_ep1",
            "locales": {"en": {"episode_id": "garden_adventure_ep1"}},
        },
    )
    _write_json(quests / "garden_adventure" / "garden_adventure.json", combined)

    # A per-locale line with a shorter Hebrew story.
    english_rows = [
        _sentence(1, "{{pet_name}} was hungry.", "{{pet_name}} היה רעב."),
        _sentence(2, "He found a basket.", "הוא מצא סל."),
        _sentence(3, "He shared the food.", "הוא חלק את האוכל."),
    ]
    english = {
        "meta": {"generated_at": "2026-05-20T21:27:16Z"},
        "quest_id": "hungry_faun_01",
        "quest_line_id": "hungry_faun",
        "locale": "en",
        "theme": "food_and_garden",
        "title": "The Hungry Faun",
        "summary": "A hungry faun finds lunch.",
        "allowed_pet_type_ids": [10],
        "unlock_cost": 25,
        "episodes": [
            {
                "episode_id": "hungry_faun_01_ep1",
                "title": "The Empty Basket",
                "story_sentences": _locale_sentences(english_rows, "en"),
                "vocabulary_targets": ["garden"],
                "quiz": _legacy_quiz("LEGACY-FAUN"),
            }
        ],
    }
    hebrew = {
        "meta": {"generated_at": "2026-05-20T21:27:16Z"},
        "quest_id": "hungry_faun_01",
        "quest_line_id": "hungry_faun",
        "locale": "he",
        "theme": "vegetables",
        "title": "הפאון הרעב",
        "summary": "placeholder",
        "allowed_pet_type_ids": [10],
        "unlock_cost": 25,
        "episodes": [
            {
                "episode_id": "hungry_faun_01_ep1",
                "title": "הסל הריק",
                "story_sentences": _locale_sentences(
                    english_rows[:1] + [_sentence(9, "orphan", "יתום")], "he"
                ),
            }
        ],
    }
    _write_json(quests / "en" / "hungry_faun_01.json", english)
    _write_json(quests / "he" / "hungry_faun_01.json", hebrew)


class MigrationTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.quests = self.root / "quests"
        self.content = self.root / "content"
        self.db_path = create_vocabulary_db(self.root / "vocab.db")
        self.quests.mkdir(parents=True)
        write_legacy_quests(self.quests)
        self.config = load_config(
            root=self.root,
            environ={
                "QUESTGEN_QUESTS_DIR": str(self.quests),
                "QUESTGEN_CONTENT_DIR": str(self.content),
                "QUESTGEN_DB_PATH": str(self.db_path),
                "QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts"),
                "QUESTGEN_LOCKS_DIR": str(self.root / "locks"),
                "QUESTGEN_RUNS_DIR": str(self.root / "runs"),
            },
        )

    def tearDown(self):
        self._temp.cleanup()


    def _read_json(self, path: Path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def _run(self, **overrides):
        options = {
            "quests_root": self.quests,
            "content_root": self.content,
            "db_path": self.db_path,
            "generated_at": GENERATED_AT,
        }
        options.update(overrides)
        return migrate_legacy_lines(self.config, **options)

    def _tree_digest(self) -> dict[str, str]:
        digest = {}
        for path in sorted(self.content.rglob("*.json")):
            digest[str(path.relative_to(self.content))] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
        return digest

    # -- discovery --------------------------------------------------------

    def test_discovers_combined_and_per_locale_lines(self):
        lines, skipped = discover_legacy_lines(self.quests)

        self.assertEqual({"garden_adventure", "hungry_faun"}, set(lines))
        self.assertEqual(2, len(lines["garden_adventure"].locale_data))
        self.assertEqual(["en", "he"], list(lines["hungry_faun"].locale_data))
        self.assertEqual([], skipped)

    # -- migration --------------------------------------------------------

    def test_migrates_lines_into_review_with_ordered_episodes(self):
        result = self._run(create_vocabulary_drafts=True)

        self.assertEqual(
            {"garden-adventure", "hungry-faun"},
            {line.line_id for line in result.written_lines},
        )
        garden_dir = self.content / "quest-lines" / "garden-adventure"
        bundle = load_bundle(garden_dir)
        self.assertEqual(["garden-adventure-ep1"], bundle.line.episode_order)
        self.assertEqual("draft", bundle.line.review.publish)
        self.assertEqual("stale", bundle.line.review.summary)
        self.assertEqual(50, bundle.line.unlock_cost)
        episode = bundle.episodes["garden-adventure-ep1"]
        self.assertEqual("reviewed", episode.review.english)
        self.assertEqual("reviewed", episode.review.hebrew)
        self.assertNotEqual("approved", episode.review.english)
        self.assertEqual(3, len(episode.sentences))

    def test_drops_neutral_variants_and_legacy_quizzes(self):
        self._run()

        episode_path = (
            self.content
            / "quest-lines"
            / "garden-adventure"
            / "episodes"
            / "garden-adventure-ep1.json"
        )
        raw = self._read_json(episode_path)
        serialized = json.dumps(raw, ensure_ascii=False)
        self.assertNotIn("neutral", serialized)
        self.assertNotIn("LEGACY-GARDEN", serialized)
        self.assertNotIn("LEGACY-HEBREW", serialized)
        self.assertTrue(raw["quizzes"]["en"]["questions"])
        self.assertTrue(raw["quizzes"]["he"]["questions"])

    def test_marks_partial_hebrew_stale_and_drops_orphans(self):
        result = self._run()
        migration = next(line for line in result.lines if line.line_id == "hungry-faun")
        episode_report = migration.episodes[0]
        self.assertIn(
            "hebrew_incomplete",
            {warning.code for warning in episode_report.warnings},
        )

        bundle = load_bundle(self.content / "quest-lines" / "hungry-faun")
        episode = bundle.episodes["hungry-faun-01-ep1"]
        self.assertEqual(3, len(episode.sentences))
        self.assertIsNone(episode.sentences[2].variants.he)
        self.assertEqual("stale", episode.review.hebrew)

    def test_reports_orphan_hebrew_sentences(self):
        from questgen.migration import EpisodeMigration, _build_sentences

        english_rows = [
            _sentence(1, "{{pet_name}} was hungry.", "{{pet_name}} היה רעב."),
        ]
        report = EpisodeMigration(
            legacy_episode_id="ep",
            episode_id="ep",
            sentence_count=0,
        )
        sentences, coverage = _build_sentences(
            "ep",
            {"story_sentences": _locale_sentences(english_rows, "en")},
            {
                "story_sentences": _locale_sentences(
                    english_rows + [_sentence(9, "orphan", "יתום")], "he"
                )
            },
            report,
        )

        self.assertEqual(1, len(sentences))
        self.assertEqual("full", coverage)
        self.assertIn(
            "orphan_hebrew_sentences",
            {warning.code for warning in report.warnings},
        )

    def test_drafts_unresolved_vocabulary_and_reports_targets(self):
        result = self._run(create_vocabulary_drafts=True)

        drafted = {row["value"] for row in result.drafted_targets}
        self.assertIn("גזר", drafted)

        with closing(sqlite3.connect(self.db_path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT l.state AS state FROM lemma_form lf "
                "JOIN lemma l ON l.id = lf.lemma_id "
                "WHERE lf.value = ?",
                ("גזר",),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual("draft", row["state"])

        garden = next(line for line in result.lines if line.line_id == "garden-adventure")
        target_ids = garden.episodes[0].target_ids
        self.assertIn(140, target_ids)
        self.assertIn(30, target_ids)
        self.assertEqual(3, len(target_ids))

    def test_reports_unresolved_vocabulary_without_drafting(self):
        result = self._run(create_vocabulary_drafts=False)

        unresolved = {(row["value"], row["language"]) for row in result.unresolved_targets}
        self.assertIn(("גזר", "he"), unresolved)
        with closing(sqlite3.connect(self.db_path)) as db:
            row = db.execute(
                "SELECT 1 FROM lemma_form WHERE value = ?", ("גזר",)
            ).fetchone()
        self.assertIsNone(row)

    def test_reports_incomplete_known_line(self):
        result = self._run()

        reasons = {
            row["line_id"]: row["reason"]
            for row in result.skipped
            if row["line_id"] == "hungry_carrot"
        }
        self.assertIn("hungry_carrot", KNOWN_INCOMPLETE_LINES)
        self.assertIn("hungry_carrot", reasons)

    def test_migration_is_idempotent(self):
        self._run(create_vocabulary_drafts=True)
        before = self._tree_digest()

        second = self._run(create_vocabulary_drafts=True)
        self.assertEqual([], second.written_lines)
        self.assertEqual(before, self._tree_digest())

        forced = self._run(create_vocabulary_drafts=True, force=True)
        self.assertEqual(len(forced.written_lines), 2)
        self.assertEqual(before, self._tree_digest())

    def test_dry_run_does_not_write_content(self):
        result = self._run(dry_run=True)

        self.assertFalse(self.content.exists())
        self.assertFalse(result.written_lines)
        self.assertTrue(all(line.skipped_reason is None for line in result.lines))

    def test_legacy_runtime_quests_are_not_modified(self):
        before = {
            str(path.relative_to(self.quests)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(self.quests.rglob("*.json"))
        }

        self._run()

        after = {
            str(path.relative_to(self.quests)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(self.quests.rglob("*.json"))
        }
        self.assertEqual(before, after)

    def test_migrated_content_passes_semantic_validation(self):
        self._run()

        for line_id in ("garden-adventure", "hungry-faun"):
            report = validate_line_directory(self.content / "quest-lines" / line_id)
            self.assertTrue(report.ok, msg=f"{line_id}: {report.to_dict()}")


class MigrationCliTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.quests = self.root / "quests"
        self.content = self.root / "content"
        self.db_path = create_vocabulary_db(self.root / "vocab.db")

    def tearDown(self):
        self._temp.cleanup()

    def test_cli_writes_content_and_report(self):
        write_legacy_quests(self.quests)
        report_path = self.root / "report.json"
        runner = CliRunner()

        result = runner.invoke(
            cli,
            [
                "migrate-content",
                "--quests",
                str(self.quests),
                "--content",
                str(self.content),
                "--db",
                str(self.db_path),
                "--report",
                str(report_path),
                "--no-draft-vocabulary",
            ],
            env={"QUESTGEN_QUESTS_DIR": str(self.quests)},
        )

        self.assertEqual(0, result.exit_code, msg=result.output)
        self.assertTrue(
            (self.content / "quest-lines" / "garden-adventure" / "line.json").is_file()
        )
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(2, len(report["lines"]))
        self.assertIn("unresolved_targets", report)


if __name__ == "__main__":
    unittest.main()
