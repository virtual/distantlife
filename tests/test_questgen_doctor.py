from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner

from questgen.cli import cli
from questgen.config import load_config
from questgen.doctor import REQUIRED_TABLES, run_doctor
from questgen.testing import FakeLLMClient

CONFIG_TEXT = """
[models]
english = "qwen3:8b"
hebrew = "aya-expanse:8b"
summary = "aya-expanse:8b"
quiz = "qwen3:8b"

[paths]
content = "content"
quests = "quests"
prompts = "prompts"
runs = "runs"
db = "distantlife.db"
"""


def create_database(path: Path, tables: tuple[str, ...] = REQUIRED_TABLES) -> None:
    connection = sqlite3.connect(path)
    try:
        for table in tables:
            connection.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()


class QuestgenDoctorTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        for name in ("content", "quests", "prompts", "runs"):
            (self.root / name).mkdir()
        self.db_path = self.root / "distantlife.db"
        create_database(self.db_path)
        self.config_path = self.root / "questgen.toml"
        self.config_path.write_text(CONFIG_TEXT, encoding="utf-8")
        self.config = load_config(self.config_path, environ={})

    def tearDown(self):
        self._temp.cleanup()

    def test_offline_report_is_ok(self):
        report = run_doctor(self.config, offline=True)
        statuses = {result.name: result.status for result in report.results}

        self.assertTrue(report.ok)
        self.assertEqual("ok", statuses["python"])
        self.assertEqual("ok", statuses["database"])
        self.assertEqual("skip", statuses["ollama"])
        self.assertEqual("skip", statuses["gpu"])

    def test_online_report_with_fake_client_is_ok(self):
        client = FakeLLMClient(models=["qwen3:8b", "aya-expanse:8b"])
        report = run_doctor(self.config, client=client)
        statuses = {result.name: result.status for result in report.results}

        self.assertTrue(report.ok)
        self.assertEqual("ok", statuses["ollama"])

    def test_missing_model_is_reported(self):
        client = FakeLLMClient(models=["qwen3:8b"])
        report = run_doctor(self.config, client=client)
        ollama = next(result for result in report.results if result.name == "ollama")

        self.assertFalse(report.ok)
        self.assertEqual("fail", ollama.status)
        self.assertIn("aya-expanse:8b", ollama.message)

    def test_unsupported_provider_is_reported(self):
        self.config_path.write_text(
            CONFIG_TEXT + '\n[llm]\nprovider = "openai"\n',
            encoding="utf-8",
        )
        config = load_config(self.config_path, environ={})

        report = run_doctor(config, offline=True)
        provider = next(result for result in report.results if result.name == "provider")

        self.assertFalse(report.ok)
        self.assertEqual("fail", provider.status)
        self.assertIn("openai", provider.message)

    def test_missing_database_is_reported(self):
        report = run_doctor(
            self.config,
            offline=True,
            db_path=self.root / "missing.db",
        )
        database = next(result for result in report.results if result.name == "database")

        self.assertFalse(report.ok)
        self.assertEqual("fail", database.status)

    def test_missing_table_is_reported(self):
        broken_db = self.root / "broken.db"
        create_database(broken_db, tuple(table for table in REQUIRED_TABLES if table != "sense"))

        report = run_doctor(self.config, offline=True, db_path=broken_db)
        database = next(result for result in report.results if result.name == "database")

        self.assertFalse(report.ok)
        self.assertEqual("fail", database.status)
        self.assertIn("sense", database.message)

    def test_cli_offline_succeeds(self):
        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "doctor",
                "--offline",
                "--config",
                str(self.config_path),
                "--db",
                str(self.db_path),
            ],
        )

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("[OK  ] python", result.output)
        self.assertIn("offline mode", result.output)

    def test_cli_json_output(self):
        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "doctor",
                "--offline",
                "--json",
                "--config",
                str(self.config_path),
                "--db",
                str(self.db_path),
            ],
        )

        self.assertEqual(0, result.exit_code, result.output)
        payload = json.loads(result.output)
        self.assertTrue(payload["ok"])
        self.assertTrue(any(check["name"] == "database" for check in payload["checks"]))

    def test_cli_failure_exit_code(self):
        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "doctor",
                "--offline",
                "--config",
                str(self.config_path),
                "--db",
                str(self.root / "missing.db"),
            ],
        )

        self.assertEqual(1, result.exit_code, result.output)
        self.assertIn("[FAIL] database", result.output)


if __name__ == "__main__":
    unittest.main()
