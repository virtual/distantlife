from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from questgen.cli import cli
from questgen.content import load_bundle
from questgen.store import read_json, write_json
from questgen.testing import FakeLLMClient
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
EPISODE_ONE = "episodes/garden-adventure-ep01.json"
EPISODE_TWO = "episodes/garden-adventure-ep02.json"

HEBREW_RESPONSES = [
    {"male": "הוא היה רעב מאוד.", "female": "היא הייתה רעבה מאוד."},
    {"male": "הוא לקח סל לגן.", "female": "היא לקחה סל לגן."},
    {"male": "הוא שם את הזרע באדמה.", "female": "היא שמה את הזרע באדמה."},
]


class HebrewCliTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.content_dir = self.root / "content"
        self.line_dir = self.content_dir / "quest-lines" / "garden-adventure"
        shutil.copytree(FIXTURE_LINE, self.line_dir)
        self.db_path = create_vocabulary_db(self.root / "vocab.db")
        self.runner = CliRunner()
        self.env = {
            "QUESTGEN_CONTENT_DIR": str(self.content_dir),
            "QUESTGEN_DB_PATH": str(self.db_path),
            "QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts"),
        }

    def tearDown(self):
        self._temp.cleanup()

    def invoke(self, *args: str, env: dict[str, str] | None = None):
        return self.runner.invoke(cli, list(args), env=env or self.env)

    def test_translate_writes_hebrew_and_marks_downstream_stale(self):
        fake = FakeLLMClient(responses=HEBREW_RESPONSES)

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke("hebrew", "translate", "garden-adventure/ep01")

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("translated 3 sentence(s) in 3 model call(s)", result.output)

        bundle = load_bundle(self.line_dir)
        episode = bundle.episodes["garden-adventure-ep01"]
        self.assertEqual("generated", episode.review.hebrew)
        self.assertEqual("hebrew-v1", episode.hebrew_generation.prompt_version)
        self.assertEqual(
            "הוא לקח סל לגן.",
            episode.sentences[1].variants.he.male,
        )
        self.assertEqual("stale", bundle.line.review.summary)
        self.assertEqual("stale", episode.review.quiz.he)

    def test_translate_refuses_unapproved_english(self):
        result = self.invoke("hebrew", "translate", "garden-adventure/ep02")

        self.assertEqual(1, result.exit_code)
        self.assertIn("English must be approved", result.output)

    def test_stale_only_translates_only_missing_and_stale_rows(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["sentences"][0]["hebrew_stale"] = True
        episode["sentences"][1]["variants"]["he"] = None
        write_json(path, episode)
        before = read_json(path)
        fake = FakeLLMClient(responses=[HEBREW_RESPONSES[0], HEBREW_RESPONSES[1]])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "hebrew",
                "translate",
                "garden-adventure/ep01",
                "--stale-only",
            )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("translated 2 sentence(s)", result.output)
        self.assertEqual(2, len(fake.calls))
        after = read_json(path)
        self.assertEqual(
            before["sentences"][2]["variants"]["he"],
            after["sentences"][2]["variants"]["he"],
        )
        self.assertFalse(after["sentences"][0]["hebrew_stale"])

    def test_nothing_to_translate_leaves_the_file_untouched(self):
        before = read_json(self.line_dir / EPISODE_ONE)

        with mock.patch("questgen.cli.client_from_config") as factory:
            result = self.invoke(
                "hebrew",
                "translate",
                "garden-adventure/ep01",
                "--stale-only",
            )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("nothing to translate", result.output)
        factory.assert_not_called()
        self.assertEqual(before, read_json(self.line_dir / EPISODE_ONE))

    def test_failed_translation_leaves_the_file_unchanged(self):
        before = read_json(self.line_dir / EPISODE_ONE)
        bad = {"male": "הוא took סל.", "female": "היא לקחה סל."}
        fake = FakeLLMClient(responses=[bad])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "hebrew",
                "translate",
                "garden-adventure/ep01",
                "--max-attempts",
                "1",
            )

        self.assertEqual(1, result.exit_code)
        self.assertIn("hebrew_latin_text", result.output)
        self.assertEqual(before, read_json(self.line_dir / EPISODE_ONE))

    def test_validate_accepts_the_fixture(self):
        result = self.invoke("hebrew", "validate", "garden-adventure/ep01")

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("OK", result.output)

    def test_validate_rejects_latin_letters(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["sentences"][0]["variants"]["he"]["male"] = "הוא was רעב מאוד."
        write_json(path, episode)

        result = self.invoke("hebrew", "validate", "garden-adventure/ep01")

        self.assertEqual(1, result.exit_code)
        self.assertIn("hebrew_latin_text", result.output)

    def test_validate_json_output(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["sentences"][0]["variants"]["he"]["male"] = ""
        write_json(path, episode)

        result = self.invoke(
            "hebrew",
            "validate",
            "garden-adventure/ep01",
            "--json",
        )

        self.assertEqual(1, result.exit_code)
        payload = json.loads(result.output)
        self.assertFalse(payload["ok"])
        self.assertIn("empty_hebrew_variant", {issue["code"] for issue in payload["issues"]})

    def test_validate_without_database_warns_and_skips_coverage(self):
        env = dict(self.env)
        env["QUESTGEN_DB_PATH"] = str(self.root / "missing.db")

        result = self.invoke("hebrew", "validate", "garden-adventure/ep01", env=env)

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("vocabulary_unavailable", result.output)

    def test_translate_without_database_fails_clearly(self):
        env = dict(self.env)
        env["QUESTGEN_DB_PATH"] = str(self.root / "missing.db")

        result = self.invoke(
            "hebrew",
            "translate",
            "garden-adventure/ep01",
            env=env,
        )

        self.assertEqual(1, result.exit_code)
        self.assertIn("vocabulary_unavailable", result.output)

    def test_episode_without_hebrew_fails_validation(self):
        result = self.invoke("hebrew", "validate", "garden-adventure/ep02")

        self.assertEqual(1, result.exit_code)
        self.assertIn("missing_hebrew_variant", result.output)


if __name__ == "__main__":
    unittest.main()
