"""Tests for assembling and publishing the runtime quest JSON."""

from __future__ import annotations

import copy
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner

from quest_content import validate_quest_content
from questgen.cli import cli
from questgen.config import load_config
from questgen.content import load_bundle
from questgen.publish import (
    PublishError,
    build_runtime_quest,
    publish_bundle,
    publish_line,
    published_episode_order,
    quest_publish_path,
    validate_publish,
)
from tests.questgen_vocab_support import create_vocabulary_db

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_LINE = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "questgen"
    / "content"
    / "quest-lines"
    / "garden-adventure"
)
LINE_ID = "garden-adventure"
EPISODE_ONE = "garden-adventure-ep01"
EPISODE_TWO = "garden-adventure-ep02"
EPISODE_THREE = "garden-adventure-ep03"


class PublishTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.content_dir = self.root / "content"
        self.quests_dir = self.root / "quests"
        self.line_dir = self.content_dir / "quest-lines" / LINE_ID
        shutil.copytree(FIXTURE_LINE, self.line_dir)

        first = json.loads(
            (self.line_dir / "episodes" / f"{EPISODE_ONE}.json").read_text(
                encoding="utf-8"
            )
        )
        second = copy.deepcopy(first)
        second["episode_id"] = EPISODE_TWO
        self._write_json(
            self.line_dir / "episodes" / f"{EPISODE_ONE}.json", first
        )
        self._write_json(
            self.line_dir / "episodes" / f"{EPISODE_TWO}.json", second
        )

        line = json.loads(
            (self.line_dir / "line.json").read_text(encoding="utf-8")
        )
        line["episode_order"] = [EPISODE_ONE, EPISODE_TWO]
        line["review"]["publish"] = "draft"
        self._write_json(self.line_dir / "line.json", line)

        self.db_path = create_vocabulary_db(self.root / "vocab.db")
        self.config = self._config()

    def tearDown(self):
        self._temp.cleanup()

    # -- helpers ----------------------------------------------------------

    def _config(self, **overrides):
        environ = {
            "QUESTGEN_CONTENT_DIR": str(self.content_dir),
            "QUESTGEN_QUESTS_DIR": str(self.quests_dir),
            "QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts"),
            "QUESTGEN_LOCKS_DIR": str(self.root / "locks"),
            "QUESTGEN_RUNS_DIR": str(self.root / "runs"),
            "QUESTGEN_DB_PATH": str(self.db_path),
        }
        environ.update(overrides)
        return load_config(root=self.root, environ=environ)

    @staticmethod
    def _write_json(path, value):
        path.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _read_json(self, path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def _bundle(self):
        return load_bundle(self.line_dir)

    def _episode_path(self, episode_id):
        return self.line_dir / "episodes" / f"{episode_id}.json"

    def _edit_episode(self, episode_id, mutator):
        path = self._episode_path(episode_id)
        payload = self._read_json(path)
        mutator(payload)
        self._write_json(path, payload)

    def _edit_line(self, mutator):
        path = self.line_dir / "line.json"
        payload = self._read_json(path)
        mutator(payload)
        self._write_json(path, payload)

    def _publish(self, **kwargs):
        return publish_bundle(self.config, self._bundle(), **kwargs)

    # -- assembly ---------------------------------------------------------

    def test_golden_runtime_json(self):
        payload = build_runtime_quest(
            self._bundle(), generated_at="2026-12-08T00:00:00Z"
        )
        golden = self._read_json(
            REPO_ROOT
            / "tests"
            / "fixtures"
            / "questgen"
            / "published"
            / "garden-adventure.json"
        )
        self.assertEqual(golden, payload)

    def test_build_runtime_quest_shape(self):
        payload = build_runtime_quest(
            self._bundle(), generated_at="2026-12-08T00:00:00Z"
        )
        self.assertEqual("2.0.0", payload["meta"]["schema_version"])
        self.assertEqual("quest_pipeline_v1", payload["meta"]["generator"])
        self.assertEqual("2026-12-08T00:00:00Z", payload["meta"]["generated_at"])
        self.assertEqual(LINE_ID, payload["quest_id"])
        self.assertEqual(LINE_ID, payload["quest_line_id"])
        self.assertEqual(50, payload["unlock_cost"])
        self.assertEqual([10], payload["allowed_pet_type_ids"])
        self.assertEqual({"en", "he"}, set(payload["locales"]))
        for locale in ("en", "he"):
            data = payload["locales"][locale]
            self.assertEqual(locale, data["locale"])
            self.assertEqual("vegetables", data["theme"])
            self.assertEqual([EPISODE_ONE, EPISODE_TWO], [
                episode["episode_id"] for episode in data["episodes"]
            ])

    def test_runtime_payload_strips_authoring_fields(self):
        payload = build_runtime_quest(self._bundle())
        episode = payload["locales"]["en"]["episodes"][0]
        self.assertNotIn("storyline_en", episode)
        self.assertNotIn("characters", episode)
        self.assertNotIn("targets", episode)
        self.assertNotIn("review", episode)
        self.assertNotIn("generation", episode)
        self.assertNotIn("hebrew_stale", json.dumps(payload))

        sentence = episode["story_sentences"][0]
        self.assertEqual({"id", "male", "female"}, set(sentence))
        self.assertNotIn("neutral", sentence)

        quiz = episode["quiz"]
        self.assertEqual({"questions"}, set(quiz))
        self.assertNotIn("sentence_building_steps", quiz)

    def test_build_runtime_quest_can_allow_incomplete_draft_preview(self):
        def drop_hebrew(payload):
            for sentence in payload["sentences"]:
                sentence["variants"].pop("he", None)

        self._edit_episode(EPISODE_ONE, drop_hebrew)
        with self.assertRaises(PublishError):
            build_runtime_quest(self._bundle())

        payload = build_runtime_quest(self._bundle(), allow_incomplete=True)
        en_episode = payload["locales"]["en"]["episodes"][0]
        he_episode = payload["locales"]["he"]["episodes"][0]
        self.assertEqual(
            en_episode["story_sentences"][0]["male"],
            he_episode["story_sentences"][0]["male"],
        )
        self.assertEqual(
            en_episode["story_sentences"][0]["female"],
            he_episode["story_sentences"][0]["female"],
        )

    def test_quiz_export_is_per_locale(self):
        payload = build_runtime_quest(self._bundle())
        en_questions = payload["locales"]["en"]["episodes"][0]["quiz"]["questions"]
        he_questions = payload["locales"]["he"]["episodes"][0]["quiz"]["questions"]
        self.assertEqual(4, len(en_questions))
        self.assertEqual(1, len(he_questions))
        self.assertEqual(
            {"cloze", "multiple_choice", "reorder", "count_sequence"},
            {question["type"] for question in en_questions},
        )
        self.assertEqual("cloze", he_questions[0]["type"])

    def test_vocabulary_target_ids_are_exported(self):
        payload = build_runtime_quest(self._bundle())
        episode = payload["locales"]["en"]["episodes"][0]
        self.assertEqual([136, 140], episode["vocabulary_target_ids"])
        self.assertEqual([], episode["vocabulary_targets"])

    def test_pass_thresholds_are_omitted_by_default(self):
        payload = build_runtime_quest(self._bundle())
        self.assertNotIn("pass_threshold", payload)
        for locale in ("en", "he"):
            for episode in payload["locales"][locale]["episodes"]:
                self.assertNotIn("pass_threshold", episode)

    def test_pass_thresholds_are_exported_when_configured(self):
        self._edit_line(lambda line: line.update(pass_threshold=0.8))
        self._edit_episode(
            EPISODE_ONE, lambda episode: episode.update(pass_threshold=0.9)
        )

        payload = build_runtime_quest(self._bundle())
        self.assertEqual(0.8, payload["pass_threshold"])
        for locale in ("en", "he"):
            episodes = payload["locales"][locale]["episodes"]
            self.assertEqual(0.9, episodes[0]["pass_threshold"])
            self.assertNotIn("pass_threshold", episodes[1])

    # -- gates ------------------------------------------------------------

    def test_validate_publish_passes_for_clean_line(self):
        report = validate_publish(self.config, self._bundle())
        self.assertEqual([], [(i.code, i.message) for i in report.errors])

    def test_summary_gate(self):
        self._edit_line(lambda line: line["review"].update(summary="generated"))
        report = validate_publish(self.config, self._bundle())
        self.assertIn("summary_not_approved", {i.code for i in report.errors})

    def test_english_gate(self):
        self._edit_episode(
            EPISODE_ONE, lambda ep: ep["review"].update(english="generated")
        )
        report = validate_publish(self.config, self._bundle())
        self.assertIn("not_approved", {i.code for i in report.errors})

    def test_hebrew_gate(self):
        self._edit_episode(
            EPISODE_ONE, lambda ep: ep["review"].update(hebrew="generated")
        )
        report = validate_publish(self.config, self._bundle())
        self.assertIn("not_approved", {i.code for i in report.errors})

    def test_quiz_gate(self):
        self._edit_episode(
            EPISODE_ONE, lambda ep: ep["review"]["quiz"].update(he="generated")
        )
        report = validate_publish(self.config, self._bundle())
        self.assertIn("not_approved", {i.code for i in report.errors})

    def test_stale_hebrew_gate(self):
        def mutate(episode):
            episode["sentences"][0]["hebrew_stale"] = True

        self._edit_episode(EPISODE_ONE, mutate)
        report = validate_publish(self.config, self._bundle())
        self.assertIn("stale_hebrew", {i.code for i in report.errors})

    def test_draft_target_vocabulary_gate(self):
        db = sqlite3.connect(self.db_path)
        try:
            db.execute("UPDATE lemma SET state = 'draft' WHERE id = 140")
            db.commit()
        finally:
            db.close()
        report = validate_publish(self.config, self._bundle())
        self.assertIn(
            "target_vocabulary_not_published",
            {i.code for i in report.errors},
        )

    def test_target_coverage_gate(self):
        def mutate(episode):
            sentence = episode["sentences"][1]
            sentence["variants"]["en"]["male"] = "He took a basket outside."
            sentence["variants"]["en"]["female"] = "She took a basket outside."

        self._edit_episode(EPISODE_ONE, mutate)
        report = validate_publish(self.config, self._bundle())
        self.assertIn(
            "target_not_in_pinned_sentence",
            {i.code for i in report.errors},
        )

    # -- writing ----------------------------------------------------------

    def test_publish_writes_runtime_file_and_marks_line(self):
        result = self._publish(generated_at="2026-12-08T00:00:00Z")
        self.assertEqual(quest_publish_path(self.config, LINE_ID), result.path)
        self.assertTrue(result.path.is_file())
        self.assertIsNone(result.snapshot_path)

        payload = self._read_json(result.path)
        self.assertEqual([], validate_quest_content(payload))
        line = self._read_json(self.line_dir / "line.json")
        self.assertEqual("published", line["review"]["publish"])

    def test_snapshot_is_written_before_overwrite(self):
        first = self._publish(generated_at="2026-12-08T00:00:00Z")
        first_payload = self._read_json(first.path)

        second = self._publish(generated_at="2026-12-08T01:00:00Z")
        self.assertIsNotNone(second.snapshot_path)
        self.assertTrue(second.snapshot_path.is_file())
        self.assertEqual(first_payload, self._read_json(second.snapshot_path))
        self.assertEqual(
            "2026-12-08T01:00:00Z",
            self._read_json(second.path)["meta"]["generated_at"],
        )

    def test_publish_line_by_id(self):
        result = publish_line(self.config, LINE_ID)
        self.assertTrue(result.path.is_file())

    def test_publish_line_missing(self):
        with self.assertRaises(PublishError):
            publish_line(self.config, "missing-line")

    # -- episode order lock ----------------------------------------------

    def test_published_episode_order(self):
        path = quest_publish_path(self.config, LINE_ID)
        self.assertIsNone(published_episode_order(path))
        self._publish()
        self.assertEqual(
            [EPISODE_ONE, EPISODE_TWO], published_episode_order(path)
        )

    def test_reordering_a_published_line_is_blocked(self):
        self._publish()
        self._edit_line(
            lambda line: line.update(episode_order=[EPISODE_TWO, EPISODE_ONE])
        )
        report = validate_publish(self.config, self._bundle())
        self.assertIn("episode_order_locked", {i.code for i in report.errors})
        with self.assertRaises(PublishError):
            self._publish()

    def test_explicit_reorder_allows_republish(self):
        self._publish()
        self._edit_line(
            lambda line: line.update(episode_order=[EPISODE_TWO, EPISODE_ONE])
        )
        result = self._publish(allow_reorder=True)
        payload = self._read_json(result.path)
        self.assertEqual(
            [EPISODE_TWO, EPISODE_ONE],
            [
                episode["episode_id"]
                for episode in payload["locales"]["en"]["episodes"]
            ],
        )

    def test_appending_a_new_episode_is_allowed(self):
        self._publish()
        third = self._read_json(self._episode_path(EPISODE_TWO))
        third["episode_id"] = EPISODE_THREE
        self._write_json(self._episode_path(EPISODE_THREE), third)
        self._edit_line(
            lambda line: line.update(
                episode_order=[EPISODE_ONE, EPISODE_TWO, EPISODE_THREE]
            )
        )
        result = self._publish()
        payload = self._read_json(result.path)
        self.assertEqual(
            [EPISODE_ONE, EPISODE_TWO, EPISODE_THREE],
            [
                episode["episode_id"]
                for episode in payload["locales"]["en"]["episodes"]
            ],
        )

    def test_removing_a_published_episode_is_blocked(self):
        self._publish()
        self._edit_line(lambda line: line.update(episode_order=[EPISODE_ONE]))
        with self.assertRaises(PublishError):
            self._publish()

    # -- CLI --------------------------------------------------------------

    def _write_config(self):
        config_path = self.root / "questgen.toml"
        config_path.write_text(
            "\n".join(
                [
                    "[paths]",
                    f'content = "{self.content_dir.as_posix()}"',
                    f'quests = "{self.quests_dir.as_posix()}"',
                    f'prompts = "{(REPO_ROOT / "questgen" / "prompts").as_posix()}"',
                    f'runs = "{(self.root / "runs").as_posix()}"',
                    f'locks = "{(self.root / "locks").as_posix()}"',
                    f'db = "{self.db_path.as_posix()}"',
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return config_path

    def test_cli_publish_dry_run_does_not_write(self):
        result = CliRunner().invoke(
            cli,
            [
                "publish",
                LINE_ID,
                "--config",
                str(self._write_config()),
                "--dry-run",
            ],
        )
        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("quest_pipeline_v1", result.output)
        self.assertFalse(quest_publish_path(self.config, LINE_ID).exists())

    def test_cli_publish_writes(self):
        result = CliRunner().invoke(
            cli,
            ["publish", LINE_ID, "--config", str(self._write_config()), "--json"],
        )
        self.assertEqual(0, result.exit_code, result.output)
        self.assertTrue(quest_publish_path(self.config, LINE_ID).is_file())

    def test_cli_publish_blocks_failed_gate(self):
        self._edit_episode(
            EPISODE_ONE, lambda ep: ep["review"].update(english="generated")
        )
        result = CliRunner().invoke(
            cli,
            ["publish", LINE_ID, "--config", str(self._write_config())],
        )
        self.assertNotEqual(0, result.exit_code)
        self.assertFalse(quest_publish_path(self.config, LINE_ID).exists())


if __name__ == "__main__":
    unittest.main()
