import io
import unittest

from werkzeug.security import generate_password_hash

import tests.support  # noqa: F401  (must run before application import)
from application import app
from connections import get_db_connection


class AdminRouteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        cls.db = get_db_connection()

    def setUp(self):
        self.admin_id, self.admin_username = self._create_user(role=9, prefix="admin")
        self.user_id, self.username = self._create_user(role=1, prefix="user")
        self.word_set_id = self._get_any_existing_set_id()

    def tearDown(self):
        self._delete_user(self.admin_id)
        self._delete_user(self.user_id)
        self.db.commit()

    def _create_user(self, role, prefix):
        username = f"{prefix}_{self._suffix()}"
        user_id = (
            self.db.execute(
                """
                INSERT INTO users(username, password, created_at, preferred_lang, learning_lang, roles)
                VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                """,
                (username, generate_password_hash("ValidPassword123!"), 1, 2, int(role)),
            )
        ).lastrowid
        self.db.commit()
        return int(user_id), username

    def _delete_user(self, user_id):
        self.db.execute("DELETE FROM user_pet_unlocks WHERE user_id = ?", (int(user_id),))
        self.db.execute("DELETE FROM users WHERE id = ?", (int(user_id),))

    def _suffix(self):
        return self.db.execute("SELECT hex(randomblob(4)) AS suffix").fetchone()["suffix"]

    def _get_any_existing_set_id(self):
        row = self.db.execute("SELECT id FROM word_sets ORDER BY id ASC LIMIT 1").fetchone()
        if row is None:
            self.fail("Expected at least one seeded word set for admin tests")
        return int(row["id"])

    def _get_word_type_id(self, type_name):
        row = self.db.execute(
            "SELECT id FROM word_type WHERE type = ? LIMIT 1", (type_name,)
        ).fetchone()
        if row is None:
            self.fail(f"Expected word_type entry for {type_name}")
        return int(row["id"])

    def _login_as(self, user_id, username):
        with self.client.session_transaction() as sess:
            sess["user_id"] = int(user_id)
            sess["username"] = username
            sess["language"] = {"charcode": "en", "dir": "ltr", "learning": 2, "preferred": 1}

    def _count_set_items(self, set_id):
        row = self.db.execute(
            "SELECT COUNT(*) AS count FROM set_item WHERE word_set_id = ?",
            (int(set_id),),
        ).fetchone()
        return int(row["count"])

    def _lemma_columns(self):
        rows = self.db.execute("PRAGMA table_info(lemma)").fetchall()
        return [row["name"] for row in rows]

    def _create_temp_lemma(self, value_suffix, language_id=1, pos_id=1, value_prefix="bulk"):
        value = f"{value_prefix}-{value_suffix}"
        lemma_id = self.db.execute(
            "INSERT INTO lemma (language_id, pos_id, pronunciation, audiopath) VALUES (?, ?, ?, ?)",
            (int(language_id), int(pos_id), "", None),
        ).lastrowid
        self.db.execute(
            """
            INSERT INTO lemma_form (lemma_id, language_id, form_type, script, value, search_key, is_primary)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (lemma_id, int(language_id), "surface", "Latn", value, value.lower(), 1),
        )
        self.db.execute(
            "INSERT INTO sense (lemma_id, part_of_speech, is_primary) VALUES (?, ?, ?)",
            (lemma_id, int(pos_id), 1),
        )
        self.db.commit()
        return int(lemma_id)

    def _primary_sense_id(self, lemma_id):
        row = self.db.execute(
            "SELECT id FROM sense WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
            (int(lemma_id),),
        ).fetchone()
        self.assertIsNotNone(row)
        return int(row["id"])

    def _link_senses(self, source_sense_id, target_sense_id):
        for src, tgt in (
            (source_sense_id, target_sense_id),
            (target_sense_id, source_sense_id),
        ):
            self.db.execute(
                """
                INSERT OR IGNORE INTO sense_translation
                    (source_sense_id, target_sense_id, relation_type)
                VALUES (?, ?, 'exact')
                """,
                (int(src), int(tgt)),
            )
        self.db.commit()

    def _translation_link_count(self, first_sense_id, second_sense_id):
        row = self.db.execute(
            """
            SELECT COUNT(*) AS count
            FROM sense_translation
            WHERE (source_sense_id = ? AND target_sense_id = ?)
               OR (source_sense_id = ? AND target_sense_id = ?)
            """,
            (
                int(first_sense_id),
                int(second_sense_id),
                int(second_sense_id),
                int(first_sense_id),
            ),
        ).fetchone()
        return int(row["count"])

    def _primary_form_value(self, lemma_id):
        row = self.db.execute(
            "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
            (int(lemma_id),),
        ).fetchone()
        self.assertIsNotNone(row)
        return row["value"]

    def _delete_temp_lemma(self, lemma_id):
        self.db.execute(
            "DELETE FROM set_item WHERE sense_id IN (SELECT id FROM sense WHERE lemma_id = ?)",
            (int(lemma_id),),
        )
        self.db.execute(
            "DELETE FROM sense_translation WHERE source_sense_id IN (SELECT id FROM sense WHERE lemma_id = ?) OR target_sense_id IN (SELECT id FROM sense WHERE lemma_id = ?)",
            (int(lemma_id), int(lemma_id)),
        )
        self.db.execute("DELETE FROM sense WHERE lemma_id = ?", (int(lemma_id),))
        self.db.execute("DELETE FROM lemma_form WHERE lemma_id = ?", (int(lemma_id),))
        self.db.execute("DELETE FROM lemma WHERE id = ?", (int(lemma_id),))
        self.db.commit()

    def test_admin_home_requires_admin(self):
        self._login_as(self.user_id, self.username)
        response = self.client.get("/admin/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/", response.headers.get("Location", ""))

    def test_admin_home_renders_for_admin(self):
        self._login_as(self.admin_id, self.admin_username)
        response = self.client.get("/admin/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Admin", response.get_data(as_text=True))

    def test_admin_vocabulary_renders_for_admin(self):
        self._login_as(self.admin_id, self.admin_username)
        response = self.client.get("/admin/vocabulary/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Vocabulary", response.get_data(as_text=True))

    def test_admin_upload_page_renders_for_admin(self):
        self._login_as(self.admin_id, self.admin_username)
        response = self.client.get("/admin/upload/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Upload Vocabulary", response.get_data(as_text=True))

    def test_admin_upload_post_adds_word(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        english_word = f"adminleaf_{suffix}"
        hebrew_word = f"עלה_{suffix}"

        csv_bytes = io.BytesIO(
            (
                "English,en_pronunciation,עברית,he_pronunciation,word_type\n"
                f"{english_word},leef,{hebrew_word},aleh,noun\n"
            ).encode("utf-8")
        )

        before_count = self._count_set_items(self.word_set_id)
        try:
            response = self.client.post(
                "/admin/upload/",
                data={
                    "word_set_id": str(self.word_set_id),
                    "additional_set": "---------",
                    "file": (csv_bytes, "admin-upload.csv"),
                },
                content_type="multipart/form-data",
                follow_redirects=False,
            )

            self.assertEqual(response.status_code, 302)
            self.assertIn(
                f"/edit/set/?set_id={self.word_set_id}", response.headers.get("Location", "")
            )

            after_count = self._count_set_items(self.word_set_id)
            self.assertEqual(before_count + 1, after_count)
        finally:
            sense_rows = self.db.execute(
                """
                SELECT s.id AS sense_id, l.id AS lemma_id
                FROM sense s
                JOIN lemma l ON l.id = s.lemma_id
                JOIN lemma_form lf ON lf.lemma_id = l.id
                WHERE lf.value IN (?, ?)
                """,
                (english_word, hebrew_word),
            ).fetchall()
            for row in sense_rows:
                self.db.execute(
                    "DELETE FROM sense_translation WHERE source_sense_id = ? OR target_sense_id = ?",
                    (int(row["sense_id"]), int(row["sense_id"])),
                )
                self.db.execute("DELETE FROM set_item WHERE sense_id = ?", (int(row["sense_id"]),))
                self.db.execute("DELETE FROM sense WHERE id = ?", (int(row["sense_id"]),))
                self.db.execute(
                    "DELETE FROM lemma_form WHERE lemma_id = ?", (int(row["lemma_id"]),)
                )
                self.db.execute("DELETE FROM lemma WHERE id = ?", (int(row["lemma_id"]),))
            self.db.commit()

    def test_admin_vocabulary_bulk_archive_updates_state(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_columns = self._lemma_columns()
        if "state" not in lemma_columns:
            self.skipTest("lemma.state is not available in this schema")

        lemma_id = self._create_temp_lemma(self._suffix())
        try:
            response = self.client.post(
                "/admin/vocabulary/bulk-action/",
                data={
                    "action": "archive",
                    "lemma_ids": [str(lemma_id)],
                    "page": "1",
                    "per_page": "20",
                    "q": "",
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)
            self.assertIn("/admin/vocabulary/", response.headers.get("Location", ""))

            row = self.db.execute("SELECT state FROM lemma WHERE id = ?", (lemma_id,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual("archived", row["state"])
        finally:
            self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_bulk_publish_clears_archived_at(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_columns = self._lemma_columns()
        if "state" not in lemma_columns or "archived_at" not in lemma_columns:
            self.skipTest("lemma state archival columns are not available in this schema")

        lemma_id = self._create_temp_lemma(self._suffix())
        try:
            self.db.execute(
                "UPDATE lemma SET state = 'archived', archived_at = CURRENT_TIMESTAMP WHERE id = ?",
                (lemma_id,),
            )
            self.db.commit()

            response = self.client.post(
                "/admin/vocabulary/bulk-action/",
                data={
                    "action": "publish",
                    "lemma_ids": [str(lemma_id)],
                    "page": "1",
                    "per_page": "20",
                    "q": "",
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            row = self.db.execute(
                "SELECT state, archived_at FROM lemma WHERE id = ?", (lemma_id,)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual("published", row["state"])
            self.assertIsNone(row["archived_at"])
        finally:
            self._delete_temp_lemma(lemma_id)

    def test_admin_edit_shows_linked_translations(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        english_id = self._create_temp_lemma(suffix, language_id=1, value_prefix="linked-en")
        hebrew_id = self._create_temp_lemma(suffix, language_id=2, value_prefix="מקושר")
        try:
            hebrew_word = self._primary_form_value(hebrew_id)
            self._link_senses(
                self._primary_sense_id(english_id),
                self._primary_sense_id(hebrew_id),
            )

            response = self.client.get(f"/admin/vocabulary/edit/{english_id}/")
            self.assertEqual(response.status_code, 200)
            body = response.get_data(as_text=True)

            self.assertIn("Linked translations", body)
            self.assertIn(hebrew_word, body)
            self.assertIn(f"/admin/vocabulary/edit/{hebrew_id}/", body)
            self.assertIn('name="source_sense_id"', body)
            self.assertIn('aria-current="page" href="/admin/vocabulary/"', body)
        finally:
            self._delete_temp_lemma(english_id)
            self._delete_temp_lemma(hebrew_id)

    def test_admin_can_link_translation_from_english_lemma(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        english_id = self._create_temp_lemma(suffix, language_id=1, value_prefix="link-from-en")
        hebrew_id = self._create_temp_lemma(suffix, language_id=2, value_prefix="קישור")
        try:
            response = self.client.post(
                f"/admin/vocabulary/edit/{english_id}/",
                data={
                    "lemma_value": self._primary_form_value(english_id),
                    "vocalization": "",
                    "definition": "",
                    "pos_id": "1",
                    "state": "published",
                    "image_path": "",
                    "translation_lemma_id": str(hebrew_id),
                    "translation_word": "",
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            self.assertEqual(
                2,
                self._translation_link_count(
                    self._primary_sense_id(english_id),
                    self._primary_sense_id(hebrew_id),
                ),
            )
        finally:
            self._delete_temp_lemma(english_id)
            self._delete_temp_lemma(hebrew_id)

    def test_admin_edit_lists_multiple_translation_links(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        english_id = self._create_temp_lemma(suffix, language_id=1, value_prefix="multi-en")
        first_hebrew = self._create_temp_lemma(suffix, language_id=2, value_prefix="ראשון")
        second_hebrew = self._create_temp_lemma(suffix, language_id=2, value_prefix="שני")
        try:
            english_sense = self._primary_sense_id(english_id)
            self._link_senses(english_sense, self._primary_sense_id(first_hebrew))
            self._link_senses(english_sense, self._primary_sense_id(second_hebrew))

            response = self.client.get(f"/admin/vocabulary/edit/{english_id}/")
            body = response.get_data(as_text=True)
            self.assertIn(self._primary_form_value(first_hebrew), body)
            self.assertIn(self._primary_form_value(second_hebrew), body)
            self.assertEqual(2, body.count('action="/admin/vocabulary/unlink-translation/"'))
        finally:
            self._delete_temp_lemma(english_id)
            self._delete_temp_lemma(first_hebrew)
            self._delete_temp_lemma(second_hebrew)

    def test_admin_can_link_translation_by_exact_word_fallback(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        english_id = self._create_temp_lemma(suffix, language_id=1, value_prefix="fallback-en")
        hebrew_id = self._create_temp_lemma(suffix, language_id=2, value_prefix="גיבוי")
        try:
            response = self.client.post(
                f"/admin/vocabulary/edit/{english_id}/",
                data={
                    "lemma_value": self._primary_form_value(english_id),
                    "vocalization": "",
                    "definition": "",
                    "pos_id": "1",
                    "state": "published",
                    "image_path": "",
                    "translation_word": self._primary_form_value(hebrew_id),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(
                2,
                self._translation_link_count(
                    self._primary_sense_id(english_id),
                    self._primary_sense_id(hebrew_id),
                ),
            )
        finally:
            self._delete_temp_lemma(english_id)
            self._delete_temp_lemma(hebrew_id)

    def test_admin_unlink_removes_both_directions(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        english_id = self._create_temp_lemma(suffix, language_id=1, value_prefix="unlink-en")
        hebrew_id = self._create_temp_lemma(suffix, language_id=2, value_prefix="ביטול")
        try:
            english_sense = self._primary_sense_id(english_id)
            hebrew_sense = self._primary_sense_id(hebrew_id)
            self._link_senses(english_sense, hebrew_sense)
            self.assertEqual(2, self._translation_link_count(english_sense, hebrew_sense))

            response = self.client.post(
                "/admin/vocabulary/unlink-translation/",
                data={
                    "source_sense_id": str(english_sense),
                    "target_sense_id": str(hebrew_sense),
                    "lemma_id": str(english_id),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(0, self._translation_link_count(english_sense, hebrew_sense))
        finally:
            self._delete_temp_lemma(english_id)
            self._delete_temp_lemma(hebrew_id)

    def test_admin_translation_search_filters_by_language(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        hebrew_id = self._create_temp_lemma(suffix, language_id=2, value_prefix="חיפוש")
        try:
            hebrew_word = self._primary_form_value(hebrew_id)

            response = self.client.get(
                "/admin/vocabulary/search/",
                query_string={"q": hebrew_word, "language_id": "2"},
            )
            self.assertEqual(response.status_code, 200)
            results = response.get_json()["results"]
            self.assertIn(hebrew_id, [row["lemma_id"] for row in results])

            wrong_language = self.client.get(
                "/admin/vocabulary/search/",
                query_string={"q": hebrew_word, "language_id": "1"},
            )
            wrong_results = wrong_language.get_json()["results"]
            self.assertNotIn(hebrew_id, [row["lemma_id"] for row in wrong_results])
        finally:
            self._delete_temp_lemma(hebrew_id)

    def test_admin_vocabulary_create_page_has_duplicate_check(self):
        self._login_as(self.admin_id, self.admin_username)

        response = self.client.get("/admin/vocabulary/create/")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("admin-duplicate-panel", body)
        self.assertIn("admin-vocabulary-duplicates.js", body)

    def test_admin_vocabulary_create_prefills_translation_link(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        source_id = self._create_temp_lemma(suffix, language_id=2, value_prefix="link-src")
        try:
            response = self.client.get(
                "/admin/vocabulary/create/",
                query_string={
                    "link_lemma_id": str(source_id),
                    "language_id": "1",
                },
            )
            self.assertEqual(response.status_code, 200)
            body = response.get_data(as_text=True)
            self.assertIn('name="link_lemma_id"', body)
            self.assertIn("linked automatically", body)
            self.assertIn('value="1" selected="selected"', body)
        finally:
            self._delete_temp_lemma(source_id)

    def test_admin_vocabulary_create_links_new_translation(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix().lower()
        noun_id = self._get_word_type_id("noun")
        source_id = self._create_temp_lemma(
            suffix,
            language_id=1,
            pos_id=noun_id,
            value_prefix="link-src",
        )
        new_id = None
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": f"linked-{suffix}",
                    "vocalization": "",
                    "definition": "",
                    "language_id": "2",
                    "pos_id": str(noun_id),
                    "link_lemma_id": str(source_id),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)
            location = response.headers.get("Location", "")
            self.assertIn(f"/admin/vocabulary/edit/{source_id}/", location)

            row = self.db.execute(
                "SELECT lemma_id FROM lemma_form WHERE value = ? LIMIT 1",
                (f"linked-{suffix}",),
            ).fetchone()
            self.assertIsNotNone(row)
            new_id = int(row["lemma_id"])
            self.assertEqual(
                2,
                self._translation_link_count(
                    self._primary_sense_id(source_id),
                    self._primary_sense_id(new_id),
                ),
            )
        finally:
            if new_id is not None:
                self._delete_temp_lemma(new_id)
            self._delete_temp_lemma(source_id)

    def test_admin_vocabulary_create_link_requires_other_language(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix().lower()
        noun_id = self._get_word_type_id("noun")
        source_id = self._create_temp_lemma(
            suffix,
            language_id=1,
            pos_id=noun_id,
            value_prefix="link-src",
        )
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": f"same-lang-{suffix}",
                    "vocalization": "",
                    "definition": "",
                    "language_id": "1",
                    "pos_id": str(noun_id),
                    "link_lemma_id": str(source_id),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("different language", response.get_data(as_text=True))
            count = self.db.execute(
                "SELECT COUNT(*) AS count FROM lemma_form WHERE value = ?",
                (f"same-lang-{suffix}",),
            ).fetchone()["count"]
            self.assertEqual(0, int(count))
        finally:
            self._delete_temp_lemma(source_id)

    def test_admin_vocabulary_create_blocks_exact_duplicate(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix().lower()
        value = f"dupe-{suffix}"
        noun_id = self._get_word_type_id("noun")
        existing_id = self._create_temp_lemma(
            suffix,
            language_id=1,
            pos_id=noun_id,
            value_prefix="dupe",
        )
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": value,
                    "vocalization": "",
                    "definition": "",
                    "language_id": "1",
                    "pos_id": str(noun_id),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 200)
            body = response.get_data(as_text=True)
            self.assertIn("already exists", body)
            self.assertIn(f"/admin/vocabulary/edit/{existing_id}/", body)
            self.assertIn('name="allow_duplicate"', body)

            count = self.db.execute(
                "SELECT COUNT(*) AS count FROM lemma_form WHERE value = ?",
                (value,),
            ).fetchone()["count"]
            self.assertEqual(1, count)
        finally:
            self._delete_temp_lemma(existing_id)

    def test_admin_vocabulary_create_allows_duplicate_with_override(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix().lower()
        value = f"dupe-override-{suffix}"
        noun_id = self._get_word_type_id("noun")
        existing_id = self._create_temp_lemma(
            suffix,
            language_id=1,
            pos_id=noun_id,
            value_prefix="dupe-override",
        )
        new_id = None
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": value,
                    "vocalization": "",
                    "definition": "",
                    "language_id": "1",
                    "pos_id": str(noun_id),
                    "allow_duplicate": "1",
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            location = response.headers.get("Location", "")
            new_id = int(location.rstrip("/").split("/")[-1])
            count = self.db.execute(
                "SELECT COUNT(*) AS count FROM lemma_form WHERE value = ?",
                (value,),
            ).fetchone()["count"]
            self.assertEqual(2, count)
        finally:
            if new_id is not None:
                self._delete_temp_lemma(new_id)
            self._delete_temp_lemma(existing_id)

    def test_admin_vocabulary_create_allows_same_form_in_other_language(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix().lower()
        value = f"cross-lang-{suffix}"
        noun_id = self._get_word_type_id("noun")
        existing_id = self._create_temp_lemma(
            suffix,
            language_id=1,
            pos_id=noun_id,
            value_prefix="cross-lang",
        )
        new_id = None
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": value,
                    "vocalization": "",
                    "definition": "",
                    "language_id": "2",
                    "pos_id": str(noun_id),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            location = response.headers.get("Location", "")
            new_id = int(location.rstrip("/").split("/")[-1])
        finally:
            if new_id is not None:
                self._delete_temp_lemma(new_id)
            self._delete_temp_lemma(existing_id)

    def test_admin_vocabulary_create_moves_nikkud_to_vocalization(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        vocalized = f"שָׁלוֹם{suffix}"
        clean = f"שלום{suffix}"
        lemma_id = None
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": vocalized,
                    "vocalization": "",
                    "definition": "",
                    "language_id": "2",
                    "pos_id": str(self._get_word_type_id("noun")),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            location = response.headers.get("Location", "")
            lemma_id = int(location.rstrip("/").split("/")[-1])

            primary = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
                (lemma_id,),
            ).fetchone()
            self.assertEqual(clean, primary["value"])

            vocalization_rows = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 0",
                (lemma_id,),
            ).fetchall()
            self.assertIn(vocalized, [row["value"] for row in vocalization_rows])
        finally:
            if lemma_id is not None:
                self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_create_keeps_explicit_vocalization(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        vocalized = f"שָׁלוֹם{suffix}"
        clean = f"שלום{suffix}"
        explicit = f"שָׁלוֹם-מפורש{suffix}"
        lemma_id = None
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": vocalized,
                    "vocalization": explicit,
                    "definition": "",
                    "language_id": "2",
                    "pos_id": str(self._get_word_type_id("noun")),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            location = response.headers.get("Location", "")
            lemma_id = int(location.rstrip("/").split("/")[-1])

            primary = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
                (lemma_id,),
            ).fetchone()
            self.assertEqual(clean, primary["value"])

            vocalization_rows = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 0",
                (lemma_id,),
            ).fetchall()
            values = [row["value"] for row in vocalization_rows]
            self.assertIn(explicit, values)
            self.assertNotIn(vocalized, values)
        finally:
            if lemma_id is not None:
                self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_create_saves_vocalization_and_definition(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_value = f"create-primary-{self._suffix()}"
        vocalization = f"רָעֵב-{self._suffix()}"
        definition = f"definition-{self._suffix()}"
        lemma_id = None
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": lemma_value,
                    "vocalization": vocalization,
                    "definition": definition,
                    "language_id": "2",
                    "pos_id": str(self._get_word_type_id("noun")),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            location = response.headers.get("Location", "")
            self.assertIn("/admin/vocabulary/edit/", location)
            lemma_id = int(location.rstrip("/").split("/")[-1])

            sense_row = self.db.execute(
                "SELECT gloss FROM sense WHERE lemma_id = ? AND is_primary = 1", (lemma_id,)
            ).fetchone()
            self.assertIsNotNone(sense_row)
            self.assertEqual(definition, sense_row["gloss"])

            form_rows = self.db.execute(
                "SELECT value, is_primary FROM lemma_form WHERE lemma_id = ? ORDER BY is_primary DESC, id ASC",
                (lemma_id,),
            ).fetchall()
            self.assertEqual(lemma_value, form_rows[0]["value"])
            self.assertTrue(
                any(
                    row["value"] == vocalization and int(row["is_primary"] or 0) == 0
                    for row in form_rows
                )
            )
        finally:
            if lemma_id is not None:
                self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_create_lowercases_english_primary(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_value = f"CamelCase-{self._suffix()}"
        lemma_id = None
        try:
            response = self.client.post(
                "/admin/vocabulary/create/",
                data={
                    "lemma_value": lemma_value,
                    "vocalization": "",
                    "definition": "",
                    "language_id": "1",
                    "pos_id": str(self._get_word_type_id("noun")),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            location = response.headers.get("Location", "")
            lemma_id = int(location.rstrip("/").split("/")[-1])

            form_row = self.db.execute(
                "SELECT value, search_key FROM lemma_form WHERE lemma_id = ? AND is_primary = 1",
                (lemma_id,),
            ).fetchone()
            self.assertIsNotNone(form_row)
            self.assertEqual(lemma_value.lower(), form_row["value"])
            self.assertEqual(lemma_value.lower(), form_row["search_key"])
        finally:
            if lemma_id is not None:
                self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_create_rejects_unknown_pos(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_value = f"bad-pos-{self._suffix()}"
        response = self.client.post(
            "/admin/vocabulary/create/",
            data={
                "lemma_value": lemma_value,
                "vocalization": "",
                "definition": "",
                "language_id": "1",
                "pos_id": "not-a-number",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("valid part of speech", response.get_data(as_text=True))

        row = self.db.execute(
            "SELECT COUNT(*) AS count FROM lemma_form WHERE value = ?",
            (lemma_value,),
        ).fetchone()
        self.assertEqual(0, row["count"])

    def test_admin_vocabulary_edit_updates_vocalization_and_definition(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_id = self._create_temp_lemma(
            self._suffix(),
            language_id=2,
            pos_id=self._get_word_type_id("noun"),
            value_prefix="edit-primary",
        )
        try:
            response = self.client.post(
                f"/admin/vocabulary/edit/{lemma_id}/",
                data={
                    "lemma_value": f"edit-primary-updated-{self._suffix()}",
                    "vocalization": f"עָדְכָן-{self._suffix()}",
                    "definition": f"updated-definition-{self._suffix()}",
                    "pos_id": str(self._get_word_type_id("noun")),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            sense_row = self.db.execute(
                "SELECT gloss FROM sense WHERE lemma_id = ? AND is_primary = 1", (lemma_id,)
            ).fetchone()
            self.assertIsNotNone(sense_row)
            self.assertIn("updated-definition-", sense_row["gloss"])

            primary_row = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
                (lemma_id,),
            ).fetchone()
            self.assertIsNotNone(primary_row)
            self.assertTrue(primary_row["value"].startswith("edit-primary-updated-"))

            vocalization_rows = self.db.execute(
                "SELECT value, is_primary FROM lemma_form WHERE lemma_id = ? AND is_primary = 0",
                (lemma_id,),
            ).fetchall()
            self.assertTrue(any(row["value"].startswith("עָדְכָן-") for row in vocalization_rows))
        finally:
            self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_edit_moves_nikkud_to_vocalization(self):
        self._login_as(self.admin_id, self.admin_username)

        suffix = self._suffix()
        vocalized = f"עָדְכָן{suffix}"
        clean = f"עדכן{suffix}"
        lemma_id = self._create_temp_lemma(
            suffix,
            language_id=2,
            pos_id=self._get_word_type_id("noun"),
            value_prefix="edit-nikkud",
        )
        try:
            response = self.client.post(
                f"/admin/vocabulary/edit/{lemma_id}/",
                data={
                    "lemma_value": vocalized,
                    "vocalization": "",
                    "definition": "",
                    "pos_id": str(self._get_word_type_id("noun")),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            primary = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
                (lemma_id,),
            ).fetchone()
            self.assertEqual(clean, primary["value"])

            vocalization_rows = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 0",
                (lemma_id,),
            ).fetchall()
            self.assertIn(vocalized, [row["value"] for row in vocalization_rows])
        finally:
            self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_edit_syncs_primary_sense_pos(self):
        self._login_as(self.admin_id, self.admin_username)

        noun_id = self._get_word_type_id("noun")
        verb_id = self._get_word_type_id("verb")
        lemma_id = self._create_temp_lemma(
            self._suffix(),
            language_id=1,
            pos_id=noun_id,
            value_prefix="edit-pos",
        )
        try:
            primary_value = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
                (lemma_id,),
            ).fetchone()["value"]

            response = self.client.post(
                f"/admin/vocabulary/edit/{lemma_id}/",
                data={"lemma_value": primary_value, "pos_id": str(verb_id)},
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)

            lemma_row = self.db.execute(
                "SELECT pos_id FROM lemma WHERE id = ?",
                (lemma_id,),
            ).fetchone()
            sense_row = self.db.execute(
                "SELECT part_of_speech FROM sense WHERE lemma_id = ? AND is_primary = 1",
                (lemma_id,),
            ).fetchone()
            self.assertEqual(verb_id, lemma_row["pos_id"])
            self.assertEqual(verb_id, sense_row["part_of_speech"])
        finally:
            self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_edit_rejects_unknown_pos(self):
        self._login_as(self.admin_id, self.admin_username)

        noun_id = self._get_word_type_id("noun")
        lemma_id = self._create_temp_lemma(
            self._suffix(),
            language_id=1,
            pos_id=noun_id,
            value_prefix="edit-bad-pos",
        )
        try:
            primary_value = self.db.execute(
                "SELECT value FROM lemma_form WHERE lemma_id = ? AND is_primary = 1 LIMIT 1",
                (lemma_id,),
            ).fetchone()["value"]

            response = self.client.post(
                f"/admin/vocabulary/edit/{lemma_id}/",
                data={"lemma_value": primary_value, "pos_id": "999999"},
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 200)
            self.assertIn("valid part of speech", response.get_data(as_text=True))

            lemma_row = self.db.execute(
                "SELECT pos_id FROM lemma WHERE id = ?",
                (lemma_id,),
            ).fetchone()
            self.assertEqual(noun_id, lemma_row["pos_id"])
        finally:
            self._delete_temp_lemma(lemma_id)

    def test_admin_vocabulary_list_ignores_invalid_pos_filter(self):
        self._login_as(self.admin_id, self.admin_username)

        response = self.client.get("/admin/vocabulary/?pos_id=not-a-number")
        self.assertEqual(response.status_code, 200)

    def test_admin_vocabulary_filters_by_language_pos_and_search(self):
        self._login_as(self.admin_id, self.admin_username)

        english_suffix = self._suffix()
        hebrew_suffix = self._suffix()
        english_value = f"filter-en-{english_suffix}"
        hebrew_value = f"filter-he-{hebrew_suffix}"

        lemma_en = self._create_temp_lemma(
            english_suffix, language_id=1, pos_id=1, value_prefix="filter-en"
        )
        lemma_he = self._create_temp_lemma(
            hebrew_suffix, language_id=2, pos_id=2, value_prefix="filter-he"
        )
        try:
            response = self.client.get(
                "/admin/vocabulary/?q=filter-&language_id=1&pos_id=1&sort=name-desc",
            )
            self.assertEqual(response.status_code, 200)

            body = response.get_data(as_text=True)
            self.assertIn(english_value, body)
            self.assertNotIn(hebrew_value, body)
        finally:
            self._delete_temp_lemma(lemma_en)
            self._delete_temp_lemma(lemma_he)

    def test_edit_word_redirects_canonical_sense_id_only(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_id = self._create_temp_lemma(
            self._suffix(), language_id=1, value_prefix="sense-redirect"
        )
        try:
            sense_id = self._primary_sense_id(lemma_id)

            response = self.client.get(
                f"/edit/word/?sense_id={sense_id}", follow_redirects=False
            )
            self.assertEqual(response.status_code, 302)
            self.assertTrue(
                response.headers["Location"].endswith(
                    f"/admin/vocabulary/edit/{lemma_id}/"
                )
            )

            legacy_param = self.client.get(
                f"/edit/word/?word_id={sense_id}", follow_redirects=False
            )
            self.assertEqual(legacy_param.status_code, 302)
            self.assertTrue(
                legacy_param.headers["Location"].endswith("/admin/vocabulary/")
            )
        finally:
            self._delete_temp_lemma(lemma_id)

    def test_delete_word_set_word_uses_canonical_sense_id(self):
        self._login_as(self.admin_id, self.admin_username)

        lemma_id = self._create_temp_lemma(
            self._suffix(), language_id=1, value_prefix="set-delete"
        )
        try:
            sense_id = self._primary_sense_id(lemma_id)
            self.db.execute(
                "INSERT INTO set_item (word_set_id, sense_id) VALUES (?, ?)",
                (self.word_set_id, sense_id),
            )
            self.db.commit()

            response = self.client.post(
                "/delete/word_set_word/",
                data={
                    "sense_id": str(sense_id),
                    "word_set_id": str(self.word_set_id),
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)
            remaining = self.db.execute(
                "SELECT COUNT(*) AS count FROM set_item WHERE word_set_id = ? AND sense_id = ?",
                (self.word_set_id, sense_id),
            ).fetchone()["count"]
            self.assertEqual(0, int(remaining))
        finally:
            self._delete_temp_lemma(lemma_id)


if __name__ == "__main__":
    unittest.main()
