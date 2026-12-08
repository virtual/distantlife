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
LINE_FILE = "line.json"
EPISODE_TWO = "episodes/garden-adventure-ep02.json"

EN_SUMMARY = "{{pet_name}} finds a carrot in the garden and brings it home."
HE_SUMMARY = "{{pet_name}} מוצא גזר בגן ומביא אותו הביתה."

EP02_HEBREW = {
    0: {"male": "הוא משקה את הזרע כל בוקר.", "female": "היא משקה את הזרע כל בוקר."},
    1: {"male": "יום אחד נבט ירוק קטן מופיע.", "female": "יום אחד נבט ירוק קטן מופיע."},
}


class SummaryCliTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.content_dir = self.root / "content"
        self.line_dir = self.content_dir / "quest-lines" / "garden-adventure"
        shutil.copytree(FIXTURE_LINE, self.line_dir)
        self.runner = CliRunner()
        self.env = {
            "QUESTGEN_CONTENT_DIR": str(self.content_dir),
            "QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts"),
        }

    def tearDown(self):
        self._temp.cleanup()

    def approve_english(self):
        path = self.line_dir / EPISODE_TWO
        episode = read_json(path)
        episode["review"]["english"] = "approved"
        write_json(path, episode)

    def approve_hebrew(self):
        path = self.line_dir / EPISODE_TWO
        episode = read_json(path)
        for index, variants in EP02_HEBREW.items():
            episode["sentences"][index]["variants"]["he"] = variants
        episode["review"]["hebrew"] = "approved"
        write_json(path, episode)

    def invoke(self, *args: str):
        return self.runner.invoke(cli, list(args), env=self.env)

    def test_generates_english_summary_and_writes_the_line(self):
        self.approve_english()
        fake = FakeLLMClient(responses=[{"summary": EN_SUMMARY}])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "summary",
                "generate",
                str(self.line_dir),
                "--locale",
                "en",
                "--force",
            )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("generated en summary in 1 attempt(s)", result.output)

        line = load_bundle(self.line_dir).line
        self.assertEqual(EN_SUMMARY, line.locales.en.summary)
        self.assertEqual("generated", line.review.summary)
        self.assertEqual("summary-v1", line.summary_generation.en.prompt_version)
        self.assertTrue(line.summary_generation.en.source_digest)
        self.assertEqual(
            "פאון אוהב גינון. הוא שותל זרעים וקוטף גזר.",
            line.locales.he.summary,
        )

    def test_generates_hebrew_summary(self):
        self.approve_hebrew()
        fake = FakeLLMClient(responses=[{"summary": HE_SUMMARY}])

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "summary",
                "generate",
                str(self.line_dir),
                "--locale",
                "he",
                "--force",
            )

        self.assertEqual(0, result.exit_code, result.output)
        line = load_bundle(self.line_dir).line
        self.assertEqual(HE_SUMMARY, line.locales.he.summary)
        self.assertEqual("summary-v1", line.summary_generation.he.prompt_version)

    def test_generates_both_locales(self):
        self.approve_english()
        self.approve_hebrew()
        fake = FakeLLMClient(
            responses=[{"summary": EN_SUMMARY}, {"summary": HE_SUMMARY}]
        )

        with mock.patch("questgen.cli.client_from_config", return_value=fake):
            result = self.invoke(
                "summary",
                "generate",
                str(self.line_dir),
                "--force",
            )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("generated en summary", result.output)
        self.assertIn("generated he summary", result.output)
        line = load_bundle(self.line_dir).line
        self.assertEqual(EN_SUMMARY, line.locales.en.summary)
        self.assertEqual(HE_SUMMARY, line.locales.he.summary)

    def test_approved_summary_requires_force(self):
        result = self.invoke("summary", "generate", str(self.line_dir), "--locale", "en")

        self.assertEqual(1, result.exit_code)
        self.assertIn("--force", result.output)

    def test_unapproved_story_leaves_the_line_unchanged(self):
        before = read_json(self.line_dir / LINE_FILE)

        with mock.patch(
            "questgen.cli.client_from_config",
            return_value=FakeLLMClient(responses=[]),
        ):
            result = self.invoke(
                "summary",
                "generate",
                str(self.line_dir),
                "--locale",
                "en",
                "--force",
            )

        self.assertEqual(1, result.exit_code)
        self.assertIn("english_story_not_approved", result.output)
        self.assertEqual(before, read_json(self.line_dir / LINE_FILE))

    def test_validate_accepts_the_fixture(self):
        result = self.invoke("summary", "validate", str(self.line_dir))

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("OK", result.output)

    def test_validate_rejects_mixed_english(self):
        path = self.line_dir / LINE_FILE
        line = read_json(path)
        line["locales"]["en"]["summary"] = "Faun picks a carrot מגן."
        write_json(path, line)

        result = self.invoke("summary", "validate", str(self.line_dir), "--locale", "en")

        self.assertEqual(1, result.exit_code)
        self.assertIn("english_summary_hebrew_text", result.output)

    def test_validate_rejects_mixed_hebrew(self):
        path = self.line_dir / LINE_FILE
        line = read_json(path)
        line["locales"]["he"]["summary"] = "Faun הולך לגן."
        write_json(path, line)

        result = self.invoke("summary", "validate", str(self.line_dir), "--locale", "he")

        self.assertEqual(1, result.exit_code)
        self.assertIn("hebrew_summary_latin_text", result.output)

    def test_validate_reports_stale_summary(self):
        path = self.line_dir / LINE_FILE
        line = read_json(path)
        line["review"]["summary"] = "stale"
        write_json(path, line)

        result = self.invoke("summary", "validate", str(self.line_dir))

        self.assertEqual(1, result.exit_code)
        self.assertIn("summary_stale", result.output)

    def test_validate_json_output(self):
        path = self.line_dir / LINE_FILE
        line = read_json(path)
        line["locales"]["he"]["summary"] = "Faun הולך לגן."
        write_json(path, line)

        result = self.invoke(
            "summary",
            "validate",
            str(self.line_dir),
            "--locale",
            "he",
            "--json",
        )

        self.assertEqual(1, result.exit_code)
        payload = json.loads(result.output)
        self.assertFalse(payload["ok"])
        self.assertIn(
            "hebrew_summary_latin_text",
            {issue["code"] for issue in payload["issues"]},
        )

    def test_unknown_line_is_reported(self):
        result = self.invoke("summary", "validate", "no-such-line")

        self.assertEqual(1, result.exit_code)
        self.assertIn("quest line not found", result.output)


if __name__ == "__main__":
    unittest.main()
