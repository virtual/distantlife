import sqlite3
import unittest
from pathlib import Path

from pos import normalize_pos, parse_pos_id, resolve_pos_id
from scripts.db_init import DbInitError, _validate_pos_integrity


class PosNormalizationTestCase(unittest.TestCase):
    def test_known_aliases_normalize_to_short_labels(self):
        cases = {
            "noun": "noun",
            "Noun": "noun",
            "verb": "verb",
            "adjective": "adj",
            "Adjective": "adj",
            "adj": "adj",
            "adverb": "adv",
            "preposition": "prep",
            "prep": "prep",
            "pronoun": "pron",
            "conjunction": "conj",
            "determiner": "det",
            "interjection": "interj",
            "numeral": "num",
            "particle": "part",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(expected, normalize_pos(raw))

    def test_unknown_label_is_lowercased_and_kept(self):
        self.assertEqual("classifier", normalize_pos("  Classifier "))

    def test_blank_values_normalize_to_empty(self):
        self.assertEqual("", normalize_pos(None))
        self.assertEqual("", normalize_pos("   "))

    def test_parse_pos_id(self):
        self.assertEqual(3, parse_pos_id("3"))
        self.assertEqual(3, parse_pos_id(3))
        self.assertIsNone(parse_pos_id("abc"))
        self.assertIsNone(parse_pos_id("0"))
        self.assertIsNone(parse_pos_id("-1"))
        self.assertIsNone(parse_pos_id(None))


class PosResolutionTestCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE word_type ("
            "id INTEGER PRIMARY KEY, "
            "type TEXT COLLATE NOCASE NOT NULL UNIQUE)"
        )
        self.db.execute("INSERT INTO word_type (id, type) VALUES (1, 'adj')")
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_alias_resolves_to_existing_row(self):
        self.assertEqual(1, resolve_pos_id(self.db, "adjective"))
        self.assertEqual(1, resolve_pos_id(self.db, "ADJ"))

    def test_unknown_label_is_created_once(self):
        first = resolve_pos_id(self.db, "Classifier")
        second = resolve_pos_id(self.db, "classifier")
        self.assertEqual(first, second)

        rows = self.db.execute(
            "SELECT id, type FROM word_type WHERE id = ?",
            (first,),
        ).fetchall()
        self.assertEqual(1, len(rows))
        self.assertEqual("classifier", rows[0]["type"])

    def test_create_false_does_not_insert(self):
        self.assertIsNone(resolve_pos_id(self.db, "classifier", create=False))
        count = self.db.execute("SELECT COUNT(*) FROM word_type").fetchone()[0]
        self.assertEqual(1, count)


class PosIntegrityValidationTestCase(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE word_type (
                id INTEGER PRIMARY KEY,
                type TEXT NOT NULL
            );
            CREATE TABLE lemma (
                id INTEGER PRIMARY KEY,
                pos_id INTEGER
            );
            CREATE TABLE sense (
                id INTEGER PRIMARY KEY,
                lemma_id INTEGER NOT NULL,
                part_of_speech INTEGER,
                is_primary INTEGER NOT NULL DEFAULT 1
            );
            INSERT INTO word_type (id, type) VALUES (1, 'noun');
            INSERT INTO word_type (id, type) VALUES (2, 'verb');
            INSERT INTO lemma (id, pos_id) VALUES (1, 1);
            INSERT INTO sense (id, lemma_id, part_of_speech, is_primary)
                VALUES (1, 1, 1, 1);
            """
        )

    def tearDown(self):
        self.db.close()

    def test_consistent_pos_data_passes(self):
        _validate_pos_integrity(self.db)

    def test_duplicate_labels_are_rejected(self):
        self.db.execute("INSERT INTO word_type (id, type) VALUES (3, 'Noun')")
        with self.assertRaisesRegex(DbInitError, "duplicate word_type labels"):
            _validate_pos_integrity(self.db)

    def test_orphan_reference_is_rejected(self):
        self.db.execute("UPDATE lemma SET pos_id = 99 WHERE id = 1")
        with self.assertRaisesRegex(DbInitError, "word_type references are missing"):
            _validate_pos_integrity(self.db)

    def test_primary_sense_drift_is_rejected(self):
        self.db.execute("UPDATE sense SET part_of_speech = 2 WHERE id = 1")
        with self.assertRaisesRegex(DbInitError, "primary sense POS"):
            _validate_pos_integrity(self.db)


class SchemaHardeningTestCase(unittest.TestCase):
    def test_schema_declares_pos_constraints(self):
        schema = Path("schema_current.sql").read_text(encoding="utf-8")
        self.assertIn("pos_id INTEGER REFERENCES word_type(id)", schema)
        self.assertIn("part_of_speech INTEGER REFERENCES word_type(id)", schema)
        self.assertIn("COLLATE NOCASE NOT NULL UNIQUE", schema)


if __name__ == "__main__":
    unittest.main()
