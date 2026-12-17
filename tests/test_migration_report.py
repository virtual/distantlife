import io
import sqlite3
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import migration_report


REPO_ROOT = Path(__file__).resolve().parents[1]


class MigrationReportTestCase(unittest.TestCase):
    def test_report_queries_do_not_reference_legacy_tables_or_columns(self):
        legacy_tokens = (
            "words_old",
            "word_translation_old",
            "word_set_words_old",
            "legacy_word_id",
            "set_name_word_id",
        )
        for sql in migration_report.REPORT_QUERIES.values():
            for token in legacy_tokens:
                self.assertNotIn(token, sql)
        self.assertNotIn(
            "word IS", migration_report.REPORT_QUERIES["words_learned_without_sense"]
        )

    def test_report_runs_against_clean_canonical_schema(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        try:
            db.executescript(
                (REPO_ROOT / "schema_current.sql").read_text(encoding="utf-8")
            )
            db.executescript(
                (REPO_ROOT / "tests" / "fixtures" / "min_seed.sql").read_text(
                    encoding="utf-8"
                )
            )
            with redirect_stdout(io.StringIO()) as output:
                has_errors = migration_report.run_report(db)
            self.assertFalse(has_errors, output.getvalue())
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
