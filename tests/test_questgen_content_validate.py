from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner

from questgen.cli import cli
from questgen.store import read_json, write_json
from questgen.validate import validate_line_directory

FIXTURE_LINES = (
    Path(__file__).parent
    / "fixtures"
    / "questgen"
    / "content"
    / "quest-lines"
)
FIXTURE_LINE = FIXTURE_LINES / "garden-adventure"
EPISODE_ONE = "episodes/garden-adventure-ep01.json"


class LineValidationTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.line_dir = self.root / "garden-adventure"
        shutil.copytree(FIXTURE_LINE, self.line_dir)

    def tearDown(self):
        self._temp.cleanup()

    def edit(self, relative: str, change) -> None:
        path = self.line_dir / relative
        value = read_json(path)
        change(value)
        write_json(path, value)

    def codes(self) -> set[str]:
        return {issue.code for issue in validate_line_directory(self.line_dir).issues}

    def test_valid_fixture_has_no_issues(self):
        report = validate_line_directory(self.line_dir)

        self.assertTrue(report.ok)
        self.assertEqual([], report.issues)

    def test_missing_episode_file_is_reported(self):
        def change(line):
            line["episode_order"].append("garden-adventure-ep03")

        self.edit("line.json", change)

        report = validate_line_directory(self.line_dir)

        self.assertFalse(report.ok)
        missing = [issue for issue in report.errors if issue.code == "missing_episode"]
        self.assertEqual(1, len(missing))
        self.assertEqual("episodes/garden-adventure-ep03.json", missing[0].path)

    def test_unlisted_episode_file_is_reported(self):
        shutil.copy(
            self.line_dir / EPISODE_ONE,
            self.line_dir / "episodes" / "garden-adventure-ep03.json",
        )

        report = validate_line_directory(self.line_dir)

        self.assertIn("unlisted_episode", {issue.code for issue in report.errors})

    def test_pass_threshold_out_of_range_is_reported(self):
        self.edit("line.json", lambda line: line.update(pass_threshold=1.5))

        report = validate_line_directory(self.line_dir)

        self.assertFalse(report.ok)

    def test_duplicate_sentence_key_is_reported(self):
        def change(episode):
            episode["sentences"][1]["key"] = "s1"

        self.edit(EPISODE_ONE, change)

        report = validate_line_directory(self.line_dir)

        self.assertIn("duplicate_sentence_key", {issue.code for issue in report.errors})

    def test_target_must_reference_an_existing_sentence(self):
        def change(episode):
            episode["targets"][0]["sentence_key"] = "s99"

        self.edit(EPISODE_ONE, change)

        report = validate_line_directory(self.line_dir)

        issue = next(
            issue for issue in report.errors if issue.code == "unknown_target_sentence"
        )
        self.assertEqual(f"{EPISODE_ONE}:targets[0].sentence_key", issue.path)

    def test_supporting_character_needs_a_gender(self):
        def change(episode):
            episode["characters"][1].pop("gender")

        self.edit(EPISODE_ONE, change)

        self.assertIn("supporting_character_gender", self.codes())

    def test_approved_hebrew_rejects_latin_letters(self):
        def change(episode):
            episode["sentences"][0]["variants"]["he"]["male"] = "הוא was רעב מאוד."

        self.edit(EPISODE_ONE, change)

        report = validate_line_directory(self.line_dir)

        issue = next(issue for issue in report.errors if issue.code == "hebrew_latin_text")
        self.assertEqual(f"{EPISODE_ONE}:sentences[0].variants.he.male", issue.path)

    def test_approved_hebrew_allows_pet_name_placeholder(self):
        def change(episode):
            episode["sentences"][0]["variants"]["he"]["male"] = (
                "{{pet_name}} היה רעב מאוד."
            )
            episode["sentences"][0]["variants"]["he"]["female"] = (
                "{{pet_name}} הייתה רעבה מאוד."
            )

        self.edit(EPISODE_ONE, change)

        report = validate_line_directory(self.line_dir)

        self.assertNotIn(
            "hebrew_latin_text", {issue.code for issue in report.errors}
        )

    def test_approved_hebrew_summary_rejects_latin_letters(self):
        def change(line):
            line["locales"]["he"]["summary"] = "פאון loves גינון."

        self.edit("line.json", change)

        report = validate_line_directory(self.line_dir)

        issue = next(issue for issue in report.errors if issue.code == "hebrew_latin_text")
        self.assertEqual("locales.he.summary", issue.path)

    def test_approved_hebrew_summary_allows_pet_name_placeholder(self):
        def change(line):
            line["locales"]["he"]["summary"] = "{{pet_name}} אוהב גינון."

        self.edit("line.json", change)

        report = validate_line_directory(self.line_dir)

        self.assertNotIn(
            "hebrew_latin_text", {issue.code for issue in report.errors}
        )

    def test_schema_errors_have_a_field_path(self):
        def change(line):
            line["pet_type_id"] = 0

        self.edit("line.json", change)

        report = validate_line_directory(self.line_dir)

        issue = next(issue for issue in report.errors if issue.code == "schema")
        self.assertEqual("line.json:pet_type_id", issue.path)

    def test_approved_english_rejects_empty_variants(self):
        def change(episode):
            episode["sentences"][0]["variants"]["en"]["male"] = ""

        self.edit(EPISODE_ONE, change)

        self.assertIn("empty_english_variant", self.codes())

    def test_schema_rejects_a_neutral_variant(self):
        def change(episode):
            episode["sentences"][0]["variants"]["en"]["neutral"] = "They planted it."

        self.edit(EPISODE_ONE, change)

        self.assertIn("schema", self.codes())

    def test_quiz_must_reference_an_existing_sentence(self):
        def change(episode):
            episode["quizzes"]["en"]["questions"][0]["sentence_id"] = "s99"

        self.edit(EPISODE_ONE, change)

        report = validate_line_directory(self.line_dir)

        self.assertIn("unknown_quiz_sentence", {issue.code for issue in report.errors})

    def test_approved_quiz_requires_approved_story(self):
        def change(episode):
            episode["review"]["hebrew"] = "generated"

        self.edit(EPISODE_ONE, change)

        self.assertIn("quiz_before_hebrew", self.codes())


class ContentCliTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.line_dir = self.root / "garden-adventure"
        shutil.copytree(FIXTURE_LINE, self.line_dir)
        self.runner = CliRunner()

    def tearDown(self):
        self._temp.cleanup()

    def test_validate_valid_line_exits_zero(self):
        result = self.runner.invoke(cli, ["content", "validate", str(self.line_dir)])

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("OK", result.output)

    def test_validate_invalid_line_exits_one(self):
        path = self.line_dir / "line.json"
        line = read_json(path)
        line["pet_type_id"] = 0
        write_json(path, line)

        result = self.runner.invoke(cli, ["content", "validate", str(self.line_dir)])

        self.assertEqual(1, result.exit_code)
        self.assertIn("[schema]", result.output)
        self.assertIn("line.json:pet_type_id", result.output)

    def test_validate_json_output_is_machine_readable(self):
        path = self.line_dir / "line.json"
        line = read_json(path)
        line["episode_order"].append("garden-adventure-ep03")
        write_json(path, line)

        result = self.runner.invoke(
            cli,
            ["content", "validate", str(self.line_dir), "--json"],
        )

        self.assertEqual(1, result.exit_code)
        payload = json.loads(result.output)
        self.assertFalse(payload["ok"])
        self.assertIn("missing_episode", {issue["code"] for issue in payload["issues"]})

    def test_validate_resolves_line_id_from_content_dir(self):
        result = self.runner.invoke(
            cli,
            ["content", "validate", "garden-adventure"],
            env={"QUESTGEN_CONTENT_DIR": str(FIXTURE_LINES.parent)},
        )

        self.assertEqual(0, result.exit_code, result.output)

    def test_validate_unknown_line_exits_one(self):
        result = self.runner.invoke(
            cli,
            ["content", "validate", "missing-line"],
            env={"QUESTGEN_CONTENT_DIR": str(self.root)},
        )

        self.assertEqual(1, result.exit_code)
        self.assertIn("quest line not found", result.output)

    def test_schema_command_prints_both_documents(self):
        result = self.runner.invoke(cli, ["content", "schema"])

        self.assertEqual(0, result.exit_code, result.output)
        payload = json.loads(result.output)
        self.assertEqual({"line", "episode"}, set(payload))

    def test_schema_command_writes_files(self):
        output_dir = self.root / "schemas"

        result = self.runner.invoke(
            cli,
            ["content", "schema", "--output", str(output_dir)],
        )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertTrue((output_dir / "line.schema.json").is_file())
        self.assertTrue((output_dir / "episode.schema.json").is_file())


if __name__ == "__main__":
    unittest.main()
