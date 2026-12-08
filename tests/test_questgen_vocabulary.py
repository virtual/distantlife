from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from questgen.config import load_config
from questgen.vocabulary import (
    SqliteVocabularyResolver,
    build_vocabulary_resolver,
    resolve_targets,
)
from tests.questgen_vocab_support import create_vocabulary_db


class SqliteVocabularyResolverTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db_path = create_vocabulary_db(self.root / "vocab.db")
        self.resolver = SqliteVocabularyResolver(self.db_path)

    def tearDown(self):
        self.resolver.close()
        self._temp.cleanup()

    def test_resolves_both_languages_through_sense_translation(self):
        target = self.resolver.resolve(20)

        self.assertIsNotNone(target)
        self.assertEqual(20, target.sense_id)
        self.assertEqual("garden", target.english)
        self.assertEqual("גן", target.hebrew)
        self.assertEqual("published", target.state)

    def test_reports_draft_lifecycle_state(self):
        target = self.resolver.resolve(30)

        self.assertEqual("seed", target.english)
        self.assertEqual("זרע", target.hebrew)
        self.assertEqual("draft", target.state)

    def test_missing_sense_returns_none(self):
        self.assertIsNone(self.resolver.resolve(999))

    def test_resolve_targets_reports_missing_senses(self):
        targets, report = resolve_targets(self.resolver, [20, 999])

        self.assertEqual([20], [target.sense_id for target in targets])
        self.assertIn("target_vocabulary_missing", {issue.code for issue in report.errors})

    def test_resolve_targets_warns_about_drafts(self):
        targets, report = resolve_targets(self.resolver, [30])

        self.assertEqual(1, len(targets))
        self.assertIn(
            "target_vocabulary_draft",
            {issue.code for issue in report.warnings},
        )
        self.assertTrue(report.ok)


class ResolverBuilderTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)

    def tearDown(self):
        self._temp.cleanup()

    def test_returns_none_when_database_is_missing(self):
        config = load_config(
            root=self.root,
            environ={"QUESTGEN_DB_PATH": str(self.root / "missing.db")},
        )

        self.assertIsNone(build_vocabulary_resolver(config))

    def test_builds_resolver_from_configured_path(self):
        db_path = create_vocabulary_db(self.root / "vocab.db")
        config = load_config(
            root=self.root,
            environ={"QUESTGEN_DB_PATH": str(db_path)},
        )

        resolver = build_vocabulary_resolver(config)

        self.assertIsNotNone(resolver)
        assert resolver is not None
        self.assertEqual("garden", resolver.resolve(20).english)
        resolver.close()


if __name__ == "__main__":
    unittest.main()
