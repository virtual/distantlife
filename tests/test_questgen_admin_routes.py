"""Route tests for the quest authoring admin blueprint.

The blueprint reads its configuration from ``current_app.config`` so these
tests can point the authoring tree at a temporary copy of the fixture content
and never touch the repository's ``content/`` directory.
"""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from werkzeug.security import generate_password_hash

import tests.support  # noqa: F401  (must run before application import)
from application import app
from connections import SQLITE_DB_PATH, get_db_connection
from questgen.content import file_content_hash, load_bundle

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
LINE_ID = "garden-adventure"
EPISODE_ONE = "garden-adventure-ep01"
EPISODE_TWO = "garden-adventure-ep02"

_FIXTURE_KEYS = (
    "QUESTGEN_CONTENT_DIR",
    "QUESTGEN_QUESTS_DIR",
    "QUESTGEN_PROMPTS_DIR",
    "QUESTGEN_LOCKS_DIR",
    "QUESTGEN_RUNS_DIR",
    "QUESTGEN_DB_PATH",
)


class QuestAdminRouteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        cls.db = get_db_connection()

    def setUp(self):
        with self.client.session_transaction() as sess:
            sess.clear()
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.content_dir = self.root / "content"
        self.quests_dir = self.root / "quests"
        self.line_dir = self.content_dir / "quest-lines" / LINE_ID
        shutil.copytree(FIXTURE_LINE, self.line_dir)
        self.line_path = self.line_dir / "line.json"
        self.episode_one_path = self.line_dir / "episodes" / f"{EPISODE_ONE}.json"

        self._saved_config = {
            key: app.config.get(key) for key in _FIXTURE_KEYS
        }
        app.config.update(
            {
                "QUESTGEN_CONTENT_DIR": str(self.content_dir),
                "QUESTGEN_QUESTS_DIR": str(self.quests_dir),
                "QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts"),
                "QUESTGEN_LOCKS_DIR": str(self.root / "locks"),
                "QUESTGEN_RUNS_DIR": str(self.root / "runs"),
                "QUESTGEN_DB_PATH": str(SQLITE_DB_PATH),
            }
        )
        self.db.execute("DELETE FROM quest_generation_jobs")
        self.db.commit()

        self.admin_id, self.admin_username = self._create_user(role=9, prefix="qadmin")
        self.user_id, self.username = self._create_user(role=1, prefix="quser")

    def tearDown(self):
        self.db.execute("DELETE FROM quest_generation_jobs")
        self._delete_user(self.admin_id)
        self._delete_user(self.user_id)
        self.db.commit()
        for key, value in self._saved_config.items():
            if value is None:
                app.config.pop(key, None)
            else:
                app.config[key] = value
        self._temp.cleanup()

    # -- fixtures ---------------------------------------------------------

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

    def _login_as(self, user_id, username):
        with self.client.session_transaction() as sess:
            sess["user_id"] = int(user_id)
            sess["username"] = username
            sess["language"] = {
                "charcode": "en",
                "dir": "ltr",
                "learning": 2,
                "preferred": 1,
            }

    def _login_admin(self):
        self._login_as(self.admin_id, self.admin_username)

    def _login_user(self):
        self._login_as(self.user_id, self.username)

    def _bundle(self):
        return load_bundle(self.line_dir)

    def _episode_payload(self, episode_id=EPISODE_ONE):
        return json.loads(
            (self.line_dir / "episodes" / f"{episode_id}.json").read_text(encoding="utf-8")
        )

    def _line_payload(self):
        return json.loads(self.line_path.read_text(encoding="utf-8"))

    def _write_line(self, payload):
        self.line_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _write_episode(self, episode_id, payload):
        path = self.line_dir / "episodes" / f"{episode_id}.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def _runtime_path(self):
        return self.quests_dir / LINE_ID / f"{LINE_ID}.json"

    def _make_two_clean_episodes(self):
        first = self._episode_payload(EPISODE_ONE)
        second = copy.deepcopy(first)
        second["episode_id"] = EPISODE_TWO
        self._write_episode(EPISODE_ONE, first)
        self._write_episode(EPISODE_TWO, second)
        line = self._line_payload()
        line["episode_order"] = [EPISODE_ONE, EPISODE_TWO]
        self._write_line(line)

    def _hash(self, path):
        return file_content_hash(path)

    # -- authorization ----------------------------------------------------

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get("/admin/quests/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_non_admin_is_redirected_home(self):
        self._login_user()
        response = self.client.get("/admin/quests/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")

    def test_admin_can_list_lines(self):
        self._login_admin()
        response = self.client.get("/admin/quests/")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Faun&#39;s Gardening Day", body)
        self.assertIn(LINE_ID, body)

    def test_line_and_episode_pages_render(self):
        self._login_admin()
        line = self.client.get(f"/admin/quests/{LINE_ID}/")
        self.assertEqual(line.status_code, 200)
        self.assertIn("The Empty Basket", line.get_data(as_text=True))

        episode = self.client.get(f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/")
        self.assertEqual(episode.status_code, 200)
        body = episode.get_data(as_text=True)
        self.assertIn("English review", body)
        self.assertIn("Hebrew review", body)

    def test_publish_screen_reports_blocking_errors(self):
        self._login_admin()
        response = self.client.get(f"/admin/quests/{LINE_ID}/publish/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("blocking error", response.get_data(as_text=True))

    def test_publish_action_writes_runtime_file(self):
        self._login_admin()
        self._make_two_clean_episodes()
        response = self.client.post(f"/admin/quests/{LINE_ID}/publish/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self._runtime_path().is_file())
        self.assertEqual("published", self._line_payload()["review"]["publish"])

    def test_publish_action_blocked_when_gates_fail(self):
        self._login_admin()
        response = self.client.post(f"/admin/quests/{LINE_ID}/publish/")
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self._runtime_path().exists())
        self.assertEqual("draft", self._line_payload()["review"]["publish"])

    def test_publish_action_requires_explicit_reorder(self):
        self._login_admin()
        self._make_two_clean_episodes()
        self.client.post(f"/admin/quests/{LINE_ID}/publish/")

        line = self._line_payload()
        line["episode_order"] = [EPISODE_TWO, EPISODE_ONE]
        self._write_line(line)

        self.client.post(f"/admin/quests/{LINE_ID}/publish/")
        stored = json.loads(self._runtime_path().read_text(encoding="utf-8"))
        self.assertEqual(
            [EPISODE_ONE, EPISODE_TWO],
            [episode["episode_id"] for episode in stored["locales"]["en"]["episodes"]],
        )

        self.client.post(
            f"/admin/quests/{LINE_ID}/publish/",
            data={"allow_reorder": "1"},
        )
        stored = json.loads(self._runtime_path().read_text(encoding="utf-8"))
        self.assertEqual(
            [EPISODE_TWO, EPISODE_ONE],
            [episode["episode_id"] for episode in stored["locales"]["en"]["episodes"]],
        )

    def test_publish_action_requires_admin(self):
        response = self.client.post(f"/admin/quests/{LINE_ID}/publish/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        self.assertFalse(self._runtime_path().exists())

    def test_publish_screen_offers_draft_preview_links(self):
        self._login_admin()
        self._make_two_clean_episodes()
        response = self.client.get(f"/admin/quests/{LINE_ID}/publish/")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Preview English", body)
        self.assertIn("preview=1", body)
        self.assertIn("preview_locale=en", body)
        self.assertIn("preview_locale=he", body)

    def test_publish_screen_offers_preview_for_incomplete_draft(self):
        self._login_admin()
        response = self.client.get(f"/admin/quests/{LINE_ID}/publish/")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("blocking error", body)
        self.assertIn("Preview English", body)

        preview = self.client.get(f"/quest/{LINE_ID}?preview=1&preview_locale=he")
        self.assertEqual(preview.status_code, 200)
        self.assertIn(
            "you are viewing unpublished authoring content",
            preview.get_data(as_text=True),
        )

    def test_admin_preview_renders_draft_without_adopted_pet(self):
        self._login_admin()
        self._make_two_clean_episodes()
        response = self.client.get(f"/quest/{LINE_ID}?preview=1&preview_locale=en")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Faun&#39;s Gardening Day", body)
        self.assertIn("you are viewing unpublished authoring content", body)

        hebrew = self.client.get(f"/quest/{LINE_ID}?preview=1&preview_locale=he")
        self.assertEqual(hebrew.status_code, 200)
        self.assertIn("יום הגינון של פאון", hebrew.get_data(as_text=True))

    def test_admin_preview_episode_and_quiz_pages(self):
        self._login_admin()
        self._make_two_clean_episodes()
        story = self.client.get(
            f"/quest/{LINE_ID}/{EPISODE_ONE}?preview=1&preview_locale=en"
        )
        self.assertEqual(story.status_code, 200)
        self.assertIn("The Empty Basket", story.get_data(as_text=True))

        quiz = self.client.get(
            f"/quiz/{LINE_ID}/{EPISODE_ONE}?preview=1&preview_locale=en"
        )
        self.assertEqual(quiz.status_code, 200)
        body = quiz.get_data(as_text=True)
        self.assertIn("you are viewing unpublished authoring content", body)
        self.assertIn("preview=1", body)

    def test_non_admin_preview_cannot_read_draft(self):
        self._login_user()
        self._make_two_clean_episodes()
        response = self.client.get(f"/quest/{LINE_ID}?preview=1&preview_locale=en")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/adopt", response.headers["Location"])
        self.assertNotIn("Faun", response.get_data(as_text=True))

    def test_preview_quiz_completion_does_not_record_progress(self):
        self._login_admin()
        self._make_two_clean_episodes()
        url = f"/quiz/{LINE_ID}/{EPISODE_ONE}?preview=1&preview_locale=en"
        state_key = f"quiz_wizard:{LINE_ID}:{EPISODE_ONE}:preview"
        normal_key = f"quiz_wizard:{LINE_ID}:{EPISODE_ONE}"

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

        with self.client.session_transaction() as sess:
            self.assertIn(state_key, sess)
            self.assertNotIn(normal_key, sess)
            state = sess[state_key]
            total = len(state["steps"])
            self.assertGreater(total, 0)
            for step in state["steps"]:
                step["completed"] = True
                step["first_try_correct"] = True
                step["earned_point"] = True
            state["score"] = total
            state["current_step"] = total
            state["finished"] = True
            sess[state_key] = state

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as sess:
            state = sess[state_key]
            self.assertTrue(state["passed"])
            self.assertFalse(state["recorded_completion"])
            self.assertEqual(0, state["xp_awarded"])

        response = self.client.post(
            f"/quiz/{LINE_ID}/{EPISODE_ONE}/submit?preview=1&preview_locale=en",
            data={"action": "finish"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("preview=1", response.headers["Location"])
        self.assertIn("preview_locale=en", response.headers["Location"])

        completion = self.db.execute(
            """
            SELECT 1 FROM user_completed_episodes
            WHERE user_id = ? AND episode_id = ?
            """,
            (self.admin_id, EPISODE_ONE),
        ).fetchone()
        self.assertIsNone(completion)

    def test_vocabulary_queue_renders(self):
        self._login_admin()
        response = self.client.get("/admin/quests/vocabulary/")
        self.assertEqual(response.status_code, 200)

    # -- path safety ------------------------------------------------------

    def test_path_unsafe_line_id_is_not_found(self):
        self._login_admin()
        response = self.client.get("/admin/quests/not-a-real-line/")
        self.assertEqual(response.status_code, 404)
        response = self.client.get("/admin/quests/..%2F..%2Fetc/")
        self.assertEqual(response.status_code, 404)

    def test_path_unsafe_episode_id_is_not_found(self):
        self._login_admin()
        response = self.client.get(f"/admin/quests/{LINE_ID}/episodes/not-real/")
        self.assertEqual(response.status_code, 404)

    # -- line editor ------------------------------------------------------

    def test_save_line_metadata_marks_summary_stale(self):
        self._login_admin()
        payload = self._line_payload()
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/",
            data={
                "pet_type_id": str(payload["pet_type_id"]),
                "theme": payload["theme"],
                "level": payload["level"],
                "unlock_cost": str(payload["unlock_cost"]),
                "title_en": payload["locales"]["en"]["title"],
                "summary_en": "A brand new English summary.",
                "title_he": payload["locales"]["he"]["title"],
                "summary_he": payload["locales"]["he"]["summary"],
                "expected_hash": self._hash(self.line_path),
            },
        )
        self.assertEqual(response.status_code, 302)
        stored = self._line_payload()
        self.assertEqual(stored["locales"]["en"]["summary"], "A brand new English summary.")
        self.assertEqual(stored["review"]["summary"], "stale")

    def test_save_line_metadata_sets_and_clears_pass_threshold(self):
        self._login_admin()
        payload = self._line_payload()
        data = {
            "pet_type_id": str(payload["pet_type_id"]),
            "theme": payload["theme"],
            "level": payload["level"],
            "unlock_cost": str(payload["unlock_cost"]),
            "pass_threshold": "90",
            "title_en": payload["locales"]["en"]["title"],
            "summary_en": payload["locales"]["en"]["summary"],
            "title_he": payload["locales"]["he"]["title"],
            "summary_he": payload["locales"]["he"]["summary"],
            "expected_hash": self._hash(self.line_path),
        }
        response = self.client.post(f"/admin/quests/{LINE_ID}/", data=data)
        self.assertEqual(response.status_code, 302)
        stored = self._line_payload()
        self.assertEqual(0.9, stored["pass_threshold"])

        data["pass_threshold"] = ""
        data["expected_hash"] = self._hash(self.line_path)
        response = self.client.post(f"/admin/quests/{LINE_ID}/", data=data)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("pass_threshold", self._line_payload())

    def test_save_line_metadata_rejects_bad_pass_threshold_without_writing(self):
        self._login_admin()
        before = self._hash(self.line_path)
        payload = self._line_payload()
        self.client.post(
            f"/admin/quests/{LINE_ID}/",
            data={
                "pet_type_id": str(payload["pet_type_id"]),
                "unlock_cost": str(payload["unlock_cost"]),
                "pass_threshold": "150",
                "title_en": payload["locales"]["en"]["title"],
                "summary_en": payload["locales"]["en"]["summary"],
                "title_he": payload["locales"]["he"]["title"],
                "summary_he": payload["locales"]["he"]["summary"],
                "expected_hash": before,
            },
        )
        self.assertEqual(self._hash(self.line_path), before)

    def test_save_line_metadata_rejects_bad_integer_without_writing(self):
        self._login_admin()
        before = self._hash(self.line_path)
        self.client.post(
            f"/admin/quests/{LINE_ID}/",
            data={
                "pet_type_id": "not-a-number",
                "unlock_cost": "50",
                "expected_hash": before,
            },
        )
        self.assertEqual(self._hash(self.line_path), before)

    def test_add_episode_appends_and_creates_file(self):
        self._login_admin()
        before = self._hash(self.line_path)
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes",
            data={
                "episode_id": "garden-adventure-ep03",
                "title_en": "A New Day",
                "title_he": "יום חדש",
                "storyline_en": "Faun wakes up.",
                "expected_hash": before,
            },
        )
        self.assertEqual(response.status_code, 302)
        stored = self._line_payload()
        self.assertEqual(
            stored["episode_order"], [EPISODE_ONE, EPISODE_TWO, "garden-adventure-ep03"]
        )
        self.assertTrue(
            (self.line_dir / "episodes" / "garden-adventure-ep03.json").is_file()
        )

    def test_add_episode_rejects_bad_id(self):
        self._login_admin()
        before = self._hash(self.line_path)
        self.client.post(
            f"/admin/quests/{LINE_ID}/episodes",
            data={"episode_id": "Bad Id", "expected_hash": before},
        )
        self.assertEqual(self._hash(self.line_path), before)
        self.assertEqual(self._line_payload()["episode_order"], [EPISODE_ONE, EPISODE_TWO])

    # -- storyline editor -------------------------------------------------

    def test_save_storyline_updates_text(self):
        self._login_admin()
        episode = self._episode_payload()
        characters = episode["characters"]
        data = {
            "title_en": episode["title"]["en"],
            "title_he": episode["title"]["he"],
            "storyline_en": "A revised storyline about a very hungry pet.",
            "expected_hash": self._hash(self.episode_one_path),
            "character_name": [character["name"] for character in characters],
            "character_role": [character["role"] for character in characters],
            "character_gender": [character.get("gender", "") for character in characters],
            "target_sense_id": [str(target["sense_id"]) for target in episode["targets"]],
            "target_sentence_key": [
                target.get("sentence_key") or "" for target in episode["targets"]
            ],
        }
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/storyline", data=data
        )
        self.assertEqual(response.status_code, 302)
        stored = self._episode_payload()
        self.assertEqual(
            stored["storyline_en"], "A revised storyline about a very hungry pet."
        )
        self.assertEqual(stored["review"]["english"], "reviewed")
        self.assertEqual(stored["review"]["hebrew"], "stale")

    def test_save_storyline_updates_pass_threshold(self):
        self._login_admin()
        episode = self._episode_payload()
        characters = episode["characters"]
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/storyline",
            data={
                "title_en": episode["title"]["en"],
                "title_he": episode["title"]["he"],
                "storyline_en": episode["storyline_en"],
                "pass_threshold": "75",
                "expected_hash": self._hash(self.episode_one_path),
                "character_name": [character["name"] for character in characters],
                "character_role": [character["role"] for character in characters],
                "character_gender": [
                    character.get("gender", "") for character in characters
                ],
                "target_sense_id": [
                    str(target["sense_id"]) for target in episode["targets"]
                ],
                "target_sentence_key": [
                    target.get("sentence_key") or ""
                    for target in episode["targets"]
                ],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(0.75, self._episode_payload()["pass_threshold"])

    def test_save_storyline_rejects_non_numeric_target_without_writing(self):
        self._login_admin()
        before = self._hash(self.episode_one_path)
        self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/storyline",
            data={
                "title_en": "x",
                "title_he": "x",
                "storyline_en": "x",
                "character_name": ["{{pet_name}}"],
                "character_role": ["pet"],
                "character_gender": [""],
                "target_sense_id": ["nope"],
                "target_sentence_key": [""],
                "expected_hash": before,
            },
        )
        self.assertEqual(self._hash(self.episode_one_path), before)

    # -- English editor ---------------------------------------------------

    def test_save_english_updates_variants_and_staleness(self):
        self._login_admin()
        episode = self._episode_payload()
        sentences = episode["sentences"]
        data = {
            "row_key": [sentence["key"] for sentence in sentences],
            "action": "save",
            "expected_hash": self._hash(self.episode_one_path),
        }
        for sentence in sentences:
            data[f"en_male_{sentence['key']}"] = sentence["variants"]["en"]["male"]
            data[f"en_female_{sentence['key']}"] = sentence["variants"]["en"]["female"]
        data["en_male_s1"] = "The pet was extremely hungry."

        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/english", data=data
        )
        self.assertEqual(response.status_code, 302)
        stored = self._episode_payload()
        self.assertEqual(stored["sentences"][0]["variants"]["en"]["male"], "The pet was extremely hungry.")
        self.assertTrue(stored["sentences"][0]["hebrew_stale"])
        self.assertEqual(stored["review"]["english"], "reviewed")
        self.assertEqual(stored["review"]["hebrew"], "stale")

    def test_add_sentence_uses_next_key(self):
        self._login_admin()
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/english",
            data={
                "action": "add",
                "expected_hash": self._hash(self.episode_one_path),
            },
        )
        self.assertEqual(response.status_code, 302)
        stored = self._episode_payload()
        self.assertEqual(stored["sentences"][-1]["key"], "s4")

    def test_delete_sentence_clears_target_pin(self):
        self._login_admin()
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/english",
            data={
                "action": "delete:s2",
                "expected_hash": self._hash(self.episode_one_path),
            },
        )
        self.assertEqual(response.status_code, 302)
        stored = self._episode_payload()
        self.assertNotIn("s2", [sentence["key"] for sentence in stored["sentences"]])
        pinned = [target for target in stored["targets"] if target["sense_id"] == 140]
        self.assertIsNone(pinned[0].get("sentence_key"))

    def test_approve_english_keeps_approved_fixture(self):
        self._login_admin()
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/english/approve",
            data={"expected_hash": self._hash(self.episode_one_path)},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._episode_payload()["review"]["english"], "approved")

    # -- Hebrew editor ----------------------------------------------------

    def test_save_hebrew_updates_variant(self):
        self._login_admin()
        episode = self._episode_payload()
        sentences = episode["sentences"]
        data = {
            "row_key": [sentence["key"] for sentence in sentences],
            "expected_hash": self._hash(self.episode_one_path),
        }
        for sentence in sentences:
            he = sentence["variants"].get("he") or {"male": "", "female": ""}
            data[f"he_male_{sentence['key']}"] = he["male"]
            data[f"he_female_{sentence['key']}"] = he["female"]
        first = sentences[0]["key"]
        data[f"he_male_{first}"] = "הוא היה רעב נורא."

        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/hebrew", data=data
        )
        self.assertEqual(response.status_code, 302)
        stored = self._episode_payload()
        self.assertEqual(stored["sentences"][0]["variants"]["he"]["male"], "הוא היה רעב נורא.")
        self.assertEqual(stored["review"]["hebrew"], "reviewed")

    def test_approve_hebrew_requires_english_approved(self):
        self._login_admin()
        # EP2 has generated English (not approved) and no Hebrew variants.
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_TWO}/hebrew/approve",
            data={"expected_hash": self._hash(self.line_dir / "episodes" / f"{EPISODE_TWO}.json")},
        )
        self.assertEqual(response.status_code, 302)
        stored = self._episode_payload(EPISODE_TWO)
        self.assertEqual(stored["review"]["hebrew"], "not_started")

    # -- quiz editor ------------------------------------------------------

    def test_save_quiz_rejects_invalid_json_without_writing(self):
        self._login_admin()
        before = self._hash(self.episode_one_path)
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/quiz",
            data={
                "locale": "en",
                "quiz_json": "{not valid json",
                "expected_hash": before,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._hash(self.episode_one_path), before)

    def test_save_quiz_persists_and_marks_reviewed(self):
        self._login_admin()
        episode = self._episode_payload()
        quiz = episode["quizzes"]["en"]
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/quiz",
            data={
                "locale": "en",
                "quiz_json": json.dumps(quiz, ensure_ascii=False),
                "expected_hash": self._hash(self.episode_one_path),
            },
        )
        self.assertEqual(response.status_code, 302)
        stored = self._episode_payload()
        self.assertEqual(stored["review"]["quiz"]["en"], "reviewed")
        self.assertEqual(len(stored["quizzes"]["en"]["questions"]), len(quiz["questions"]))

    # -- job queue --------------------------------------------------------

    def test_generate_episode_enqueues_job(self):
        self._login_admin()
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/generate",
            data={"kind": "english"},
        )
        self.assertEqual(response.status_code, 302)
        row = self.db.execute(
            "SELECT kind, line_id, episode_id, state FROM quest_generation_jobs"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["kind"], "english")
        self.assertEqual(row["episode_id"], EPISODE_ONE)
        self.assertEqual(row["state"], "queued")

    def test_generation_is_blocked_while_a_job_is_active(self):
        self._login_admin()
        self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/generate",
            data={"kind": "english"},
        )
        before = self.db.execute(
            "SELECT COUNT(*) AS count FROM quest_generation_jobs"
        ).fetchone()["count"]
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/generate",
            data={"kind": "hebrew"},
        )
        self.assertEqual(response.status_code, 302)
        after = self.db.execute(
            "SELECT COUNT(*) AS count FROM quest_generation_jobs"
        ).fetchone()["count"]
        self.assertEqual(before, after)

    def test_summary_job_and_jobs_polling_json(self):
        self._login_admin()
        response = self.client.post(
            f"/admin/quests/{LINE_ID}/summary/generate",
            data={"locale": "both"},
        )
        self.assertEqual(response.status_code, 302)
        job = self.db.execute(
            "SELECT id, kind FROM quest_generation_jobs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(job["kind"], "summary")

        listing = self.client.get("/admin/quests/jobs.json")
        self.assertEqual(listing.status_code, 200)
        payload = listing.get_json()
        self.assertEqual(payload["jobs"][0]["id"], job["id"])

        single = self.client.get(f"/admin/quests/jobs/{job['id']}.json")
        self.assertEqual(single.status_code, 200)
        self.assertEqual(single.get_json()["job"]["id"], job["id"])

        status = self.client.get(f"/admin/quests/jobs/{job['id']}/")
        self.assertEqual(status.status_code, 200)

    def test_job_pages_use_shared_progress_bar_macro(self):
        self._login_admin()
        self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/generate",
            data={"kind": "english"},
        )
        job_id = self.db.execute(
            "SELECT id FROM quest_generation_jobs ORDER BY id DESC LIMIT 1"
        ).fetchone()["id"]
        self.db.execute(
            "UPDATE quest_generation_jobs SET progress = 40 WHERE id = ?",
            (job_id,),
        )
        self.db.commit()

        for path in ("/admin/quests/jobs/", f"/admin/quests/jobs/{job_id}/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                body = response.get_data(as_text=True)
                self.assertIn('class="progressbar"', body)
                self.assertIn("progress-width-40", body)
                self.assertIn('aria-valuenow="40"', body)
                self.assertNotIn("quest-admin-progress", body)

    def test_cancel_job_updates_state(self):
        self._login_admin()
        self.client.post(
            f"/admin/quests/{LINE_ID}/episodes/{EPISODE_ONE}/generate",
            data={"kind": "english"},
        )
        job = self.db.execute(
            "SELECT id FROM quest_generation_jobs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        response = self.client.post(f"/admin/quests/jobs/{job['id']}/cancel")
        self.assertEqual(response.status_code, 302)
        state = self.db.execute(
            "SELECT state, cancel_requested FROM quest_generation_jobs WHERE id = ?",
            (job["id"],),
        ).fetchone()
        self.assertEqual(state["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
