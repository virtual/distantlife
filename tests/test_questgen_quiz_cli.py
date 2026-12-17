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
from tests.test_questgen_quiz import EN_QUESTIONS, HE_QUESTIONS

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_LINE = (
    REPO_ROOT / "tests" / "fixtures" / "questgen" / "content" / "quest-lines" / "garden-adventure"
)
EPISODE_ONE = "episodes/garden-adventure-ep01.json"
EPISODE_TWO = "episodes/garden-adventure-ep02.json"


class QuizCliTestCase(unittest.TestCase):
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

    def target(self, episode: str = "ep01") -> str:
        return f"{self.line_dir}/{episode}"

    def invoke(self, *args: str):
        return self.runner.invoke(cli, list(args), env=self.env)

    def test_generates_english_quiz_and_leaves_hebrew_untouched(self):
        before = load_bundle(self.line_dir).episodes["garden-adventure-ep01"]
        fake = FakeLLMClient(responses=[{"questions": EN_QUESTIONS}])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "quiz",
                "generate",
                self.target(),
                "--locale",
                "en",
                "--force",
            )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("generated en quiz with 10 questions", result.output)

        episode = load_bundle(self.line_dir).episodes["garden-adventure-ep01"]
        self.assertEqual("generated", episode.review.quiz.en)
        self.assertEqual(10, len(episode.quizzes.en.questions))
        self.assertEqual(3, episode.quizzes.en.sentence_building_steps)
        self.assertEqual("quiz-v3", episode.quiz_generation.en.prompt_version)
        self.assertTrue(episode.quiz_generation.en.source_digest)
        self.assertEqual(before.quizzes.he, episode.quizzes.he)

    def test_generates_hebrew_quiz(self):
        fake = FakeLLMClient(responses=[{"questions": HE_QUESTIONS}])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "quiz",
                "generate",
                self.target(),
                "--locale",
                "he",
                "--force",
            )

        self.assertEqual(0, result.exit_code, result.output)
        episode = load_bundle(self.line_dir).episodes["garden-adventure-ep01"]
        self.assertEqual("generated", episode.review.quiz.he)
        self.assertEqual(10, len(episode.quizzes.he.questions))

    def test_generates_both_locales(self):
        fake = FakeLLMClient(responses=[{"questions": EN_QUESTIONS}, {"questions": HE_QUESTIONS}])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "quiz",
                "generate",
                self.target(),
                "--force",
                "--building-steps",
                "5",
            )

        self.assertEqual(0, result.exit_code, result.output)
        episode = load_bundle(self.line_dir).episodes["garden-adventure-ep01"]
        self.assertEqual(5, episode.quizzes.en.sentence_building_steps)
        self.assertEqual(5, episode.quizzes.he.sentence_building_steps)
        self.assertEqual("generated", episode.review.quiz.en)
        self.assertEqual("generated", episode.review.quiz.he)

    def test_approved_quiz_requires_force(self):
        result = self.invoke("quiz", "generate", self.target(), "--locale", "en")

        self.assertEqual(1, result.exit_code)
        self.assertIn("--force", result.output)

    def test_failed_generation_leaves_the_episode_unchanged(self):
        before = read_json(self.line_dir / EPISODE_ONE)
        bad = dict(EN_QUESTIONS[0])
        bad["answer"] = "basket"
        bad["accepted_answers"] = ["basket"]
        bad["options"] = ["basket", "garden"]
        fake = FakeLLMClient(responses=[{"questions": [bad]}] * 3)

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "quiz",
                "generate",
                self.target(),
                "--locale",
                "en",
                "--force",
                "--max-attempts",
                "1",
            )

        self.assertEqual(1, result.exit_code)
        self.assertIn("cloze_answer_not_in_sentence", result.output)
        self.assertEqual(before, read_json(self.line_dir / EPISODE_ONE))

    def test_unapproved_story_leaves_the_episode_unchanged(self):
        before = read_json(self.line_dir / EPISODE_TWO)
        fake = FakeLLMClient(responses=[])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "quiz",
                "generate",
                self.target("ep02"),
                "--locale",
                "en",
                "--force",
            )

        self.assertEqual(1, result.exit_code)
        self.assertIn("english_story_not_approved", result.output)
        self.assertEqual(before, read_json(self.line_dir / EPISODE_TWO))

    def test_validate_accepts_the_fixture(self):
        result = self.invoke("quiz", "validate", self.target(), "--locale", "en")

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("OK", result.output)

    def test_validate_rejects_an_unknown_sentence_key(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["quizzes"]["en"]["questions"][1]["sentence_id"] = "s9"
        write_json(path, episode)

        result = self.invoke("quiz", "validate", self.target(), "--locale", "en")

        self.assertEqual(1, result.exit_code)
        self.assertIn("quiz_unknown_sentence", result.output)

    def test_validate_rejects_stale_quiz(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["review"]["quiz"]["en"] = "stale"
        write_json(path, episode)

        result = self.invoke("quiz", "validate", self.target(), "--locale", "en")

        self.assertEqual(1, result.exit_code)
        self.assertIn("quiz_stale", result.output)

    def test_validate_json_output(self):
        path = self.line_dir / EPISODE_ONE
        episode = read_json(path)
        episode["quizzes"]["he"]["questions"] = []
        write_json(path, episode)

        result = self.invoke(
            "quiz",
            "validate",
            self.target(),
            "--locale",
            "he",
            "--json",
        )

        self.assertEqual(1, result.exit_code)
        payload = json.loads(result.output)
        self.assertFalse(payload["ok"])
        self.assertIn("missing_quiz", {issue["code"] for issue in payload["issues"]})

    def test_unknown_episode_is_reported(self):
        result = self.invoke("quiz", "validate", self.target("ep99"))

        self.assertEqual(1, result.exit_code)
        self.assertIn("episode not found", result.output)


if __name__ == "__main__":
    unittest.main()
