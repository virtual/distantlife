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

VALID_DRAFT = {
    "sentences": [
        {
            "male": "{{pet_name}} felt hunger.",
            "female": "{{pet_name}} felt hunger.",
            "targets": [136],
        },
        {
            "male": "He walked to the garden.",
            "female": "She walked to the garden.",
            "targets": [140],
        },
        {
            "male": "He planted a seed.",
            "female": "She planted a seed.",
            "targets": [],
        },
    ]
}


class EnglishCliTestCase(unittest.TestCase):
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

    def test_dry_run_prints_prompt_without_writing_or_calling_a_model(self):
        before = read_json(self.line_dir / EPISODE_ONE)

        with mock.patch("questgen.cli.client_from_config") as factory:
            result = self.invoke(
                "english",
                "generate",
                "garden-adventure/ep01",
                "--dry-run",
            )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("Target vocabulary:", result.output)
        self.assertIn("{{pet_name}}", result.output)
        self.assertNotIn("previous response", result.output)
        factory.assert_not_called()
        self.assertEqual(before, read_json(self.line_dir / EPISODE_ONE))

    def test_generate_writes_draft_and_marks_downstream_stale(self):
        fake = FakeLLMClient(responses=[VALID_DRAFT])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "english",
                "generate",
                "garden-adventure/ep01",
                "--force",
            )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("generated 3 sentences in 1 attempt(s)", result.output)

        bundle = load_bundle(self.line_dir)
        episode = bundle.episodes["garden-adventure-ep01"]
        self.assertEqual("generated", episode.review.english)
        self.assertEqual(["s1", "s2", "s3"], [s.key for s in episode.sentences])
        self.assertEqual("english-v1", episode.generation.prompt_version)
        self.assertEqual("stale", bundle.line.review.summary)

    def test_approved_english_requires_force(self):
        result = self.invoke("english", "generate", "garden-adventure/ep01")

        self.assertEqual(1, result.exit_code)
        self.assertIn("--force", result.output)

    def test_generation_failure_reports_validation_errors(self):
        before = read_json(self.line_dir / EPISODE_ONE)
        bad = {
            "sentences": [
                VALID_DRAFT["sentences"][0],
                {
                    "male": "He walked to the park.",
                    "female": "She walked to the park.",
                },
                VALID_DRAFT["sentences"][2],
            ]
        }
        fake = FakeLLMClient(responses=[bad])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "english",
                "generate",
                "garden-adventure/ep01",
                "--force",
                "--max-attempts",
                "1",
            )

        self.assertEqual(1, result.exit_code)
        self.assertIn("target_not_in_pinned_sentence", result.output)
        self.assertEqual(before, read_json(self.line_dir / EPISODE_ONE))

    def test_validate_accepts_the_fixture(self):
        result = self.invoke("english", "validate", "garden-adventure/ep01")

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("OK", result.output)

    def test_validate_reports_a_missing_target(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["sentences"][1]["variants"]["en"]["male"] = "He walked to the park."
        episode["sentences"][1]["variants"]["en"]["female"] = "She walked to the park."
        write_json(path, episode)

        result = self.invoke("english", "validate", "garden-adventure/ep01")

        self.assertEqual(1, result.exit_code)
        self.assertIn("target_not_in_pinned_sentence", result.output)

    def test_validate_json_output(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["sentences"][0]["variants"]["en"]["male"] = ""
        write_json(path, episode)

        result = self.invoke(
            "english",
            "validate",
            "garden-adventure/ep01",
            "--json",
        )

        self.assertEqual(1, result.exit_code)
        payload = json.loads(result.output)
        self.assertFalse(payload["ok"])
        self.assertIn("empty_english_variant", {issue["code"] for issue in payload["issues"]})

    def test_validate_without_database_warns_and_skips_coverage(self):
        env = dict(self.env)
        env["QUESTGEN_DB_PATH"] = str(self.root / "missing.db")

        result = self.invoke("english", "validate", "garden-adventure/ep01", env=env)

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("vocabulary_unavailable", result.output)

    def test_generate_without_database_fails_clearly(self):
        env = dict(self.env)
        env["QUESTGEN_DB_PATH"] = str(self.root / "missing.db")

        result = self.invoke(
            "english",
            "generate",
            "garden-adventure/ep01",
            "--force",
            env=env,
        )

        self.assertEqual(1, result.exit_code)
        self.assertIn("vocabulary_unavailable", result.output)

    def test_unknown_episode_is_reported(self):
        result = self.invoke("english", "validate", "garden-adventure/ep99")

        self.assertEqual(1, result.exit_code)
        self.assertIn("episode not found", result.output)


if __name__ == "__main__":
    unittest.main()
