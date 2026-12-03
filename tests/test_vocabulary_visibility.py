"""Learner-facing vocabulary reads must hide unpublished lemmas.

Admins keep seeing drafts in the vocabulary editor and set editor, but the
learner pages (``/train``, ``/train/set`` and ``/quiz/set``) only expose
published lemmas and their published translations.
"""

import unittest

from flask import session

import tests.support  # noqa: F401  (must run before application import)
from application import app
from connections import get_db_connection
from helpers import get_set_by_id, get_sets, get_words_by_set_id


class VocabularyVisibilityTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        cls.db = get_db_connection()
        cls._created: list[dict] = []

    def setUp(self):
        self._created = []
        self.suffix = self.db.execute(
            "SELECT hex(randomblob(4)) AS suffix"
        ).fetchone()["suffix"]

    def tearDown(self):
        for item in reversed(self._created):
            if item["kind"] == "set":
                self.db.execute(
                    "DELETE FROM set_item WHERE word_set_id = ?", (item["id"],)
                )
                self.db.execute("DELETE FROM word_sets WHERE id = ?", (item["id"],))
            else:
                lemma_id = item["id"]
                self.db.execute(
                    "DELETE FROM sense_translation WHERE source_sense_id IN "
                    "(SELECT id FROM sense WHERE lemma_id = ?) OR target_sense_id IN "
                    "(SELECT id FROM sense WHERE lemma_id = ?)",
                    (lemma_id, lemma_id),
                )
                self.db.execute("DELETE FROM sense WHERE lemma_id = ?", (lemma_id,))
                self.db.execute("DELETE FROM lemma_form WHERE lemma_id = ?", (lemma_id,))
                self.db.execute("DELETE FROM lemma WHERE id = ?", (lemma_id,))
        self.db.commit()

    def _create_lemma(self, language_id, value, state="published"):
        lemma_id = self.db.execute(
            "INSERT INTO lemma (language_id, pos_id, pronunciation, audiopath, state) "
            "VALUES (?, ?, ?, ?, ?)",
            (int(language_id), 1, "", None, state),
        ).lastrowid
        self.db.execute(
            """
            INSERT INTO lemma_form
                (lemma_id, language_id, form_type, script, value, search_key, is_primary)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lemma_id,
                int(language_id),
                "surface",
                "Hebr" if int(language_id) == 2 else "Latn",
                value,
                value,
                1,
            ),
        )
        sense_id = self.db.execute(
            "INSERT INTO sense (lemma_id, part_of_speech, is_primary) VALUES (?, ?, 1)",
            (lemma_id, 1),
        ).lastrowid
        self._created.append({"kind": "lemma", "id": int(lemma_id)})
        return int(lemma_id), int(sense_id)

    def _link(self, source_sense_id, target_sense_id):
        self.db.execute(
            "INSERT INTO sense_translation (source_sense_id, target_sense_id, relation_type) "
            "VALUES (?, ?, 'exact')",
            (int(source_sense_id), int(target_sense_id)),
        )

    def _create_set(self, language_id, name_sense_id):
        set_id = self.db.execute(
            "INSERT INTO word_sets (imgsrc, language_id, set_name_sense_id) "
            "VALUES (?, ?, ?)",
            ("/sets/fruits.png", int(language_id), int(name_sense_id)),
        ).lastrowid
        self._created.append({"kind": "set", "id": int(set_id)})
        return int(set_id)

    def _add_item(self, set_id, sense_id):
        self.db.execute(
            "INSERT INTO set_item (word_set_id, sense_id) VALUES (?, ?)",
            (int(set_id), int(sense_id)),
        )

    def _session(self):
        return app.test_request_context("/train")

    def _make_mixed_set(self):
        """A published set with one published and one draft item."""
        _, name_sense = self._create_lemma(2, f"שם-{self.suffix}")
        published_lemma, published_sense = self._create_lemma(
            2, f"פרסם-{self.suffix}"
        )
        draft_lemma, draft_sense = self._create_lemma(
            2, f"טיוטה-{self.suffix}", state="draft"
        )
        _, english_sense = self._create_lemma(1, f"published-{self.suffix}")
        self._link(published_sense, english_sense)
        self._link(draft_sense, english_sense)
        self._link(name_sense, english_sense)

        set_id = self._create_set(2, name_sense)
        self._add_item(set_id, published_sense)
        self._add_item(set_id, draft_sense)
        return set_id, published_lemma, draft_lemma

    def test_learner_set_listing_counts_only_published_items(self):
        set_id, _, _ = self._make_mixed_set()

        with self._session():
            session["language"] = {
                "charcode": "he",
                "dir": "rtl",
                "preferred": 1,
                "learning": 2,
            }
            row = next(item for item in get_sets() if item["id"] == set_id)
            self.assertEqual(1, row["totalcount"])

            admin_row = next(
                item
                for item in get_sets(published_only=False)
                if item["id"] == set_id
            )
            self.assertEqual(2, admin_row["totalcount"])

    def test_learner_word_list_hides_draft_lemmas(self):
        set_id, _, draft_lemma = self._make_mixed_set()

        with self._session():
            session["language"] = {
                "charcode": "he",
                "dir": "rtl",
                "preferred": 1,
                "learning": 2,
            }
            learner_words = get_words_by_set_id(set_id)
            self.assertEqual(1, len(learner_words))
            self.assertNotEqual(
                draft_lemma,
                self.db.execute(
                    "SELECT lemma_id FROM sense WHERE id = ?",
                    (learner_words[0]["id"],),
                ).fetchone()["lemma_id"],
            )

            admin_words = get_words_by_set_id(set_id, published_only=False)
            self.assertEqual(2, len(admin_words))

    def test_draft_set_name_hides_whole_set_from_learners(self):
        _, name_sense = self._create_lemma(
            2, f"שם-טיוטה-{self.suffix}", state="draft"
        )
        _, item_sense = self._create_lemma(2, f"פריט-{self.suffix}")
        set_id = self._create_set(2, name_sense)
        self._add_item(set_id, item_sense)

        with self._session():
            session["language"] = {
                "charcode": "he",
                "dir": "rtl",
                "preferred": 1,
                "learning": 2,
            }
            learner_ids = {item["id"] for item in get_sets()}
            self.assertNotIn(set_id, learner_ids)

            admin_ids = {
                item["id"] for item in get_sets(published_only=False)
            }
            self.assertIn(set_id, admin_ids)

            self.assertIn(
                set_id,
                {item["id"] for item in get_sets(published_only=False)},
            )
            with self.assertRaises(IndexError):
                get_set_by_id(set_id)

    def test_admin_get_set_by_id_can_read_draft_set(self):
        _, name_sense = self._create_lemma(
            2, f"שם-טיוטה-{self.suffix}", state="draft"
        )
        _, item_sense = self._create_lemma(2, f"פריט-{self.suffix}")
        set_id = self._create_set(2, name_sense)
        self._add_item(set_id, item_sense)

        with self._session():
            session["language"] = {
                "charcode": "he",
                "dir": "rtl",
                "preferred": 1,
                "learning": 2,
            }
            row = get_set_by_id(set_id, published_only=False)
            self.assertEqual(set_id, row["id"])


if __name__ == "__main__":
    unittest.main()
