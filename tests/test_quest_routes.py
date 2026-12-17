import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from werkzeug.security import generate_password_hash

import tests.support  # noqa: F401  (must run before application import)
from application import (
    _create_quiz_state,
    _grade_quiz_step,
    _quiz_answer_text,
    _tokenize_sentence_text,
    app,
)
from connections import get_db_connection
from helpers import get_lock_icon_class, get_quest_cooldown, initialize_user_pet_unlocks
from quest_content import (
    get_episode_unlock_state,
    quiz_attempt_passed,
    resolve_pass_threshold,
)


class QuestRouteTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config["TESTING"] = True
        app.config["WTF_CSRF_ENABLED"] = False
        cls.client = app.test_client()
        cls.db = get_db_connection()

    def setUp(self):
        self.user_id, self.username = self._create_user()
        initialize_user_pet_unlocks(self.user_id)

    def tearDown(self):
        self._delete_user_data(self.user_id)
        self.db.commit()

    def _create_user(self):
        username = f"quest_user_{self.user_id_suffix()}"
        user_id = (
            self.db.execute(
                """
                INSERT INTO users(username, password, created_at, preferred_lang, learning_lang, roles)
                VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                """,
                (username, generate_password_hash("ValidPassword123!"), 1, 2, 1),
            )
        ).lastrowid
        self.db.commit()
        return int(user_id), username

    def _login(self):
        with self.client.session_transaction() as sess:
            sess.clear()  # Clear session to ensure a clean state for each test
            sess["user_id"] = self.user_id
            sess["username"] = self.username
            # Include learning_charcode so get_learning_language_charcode returns 'en'
            sess["language"] = {"charcode": "en", "dir": "ltr", "learning_charcode": "en"}

    def _create_active_pet(self, pet_type=10, name="QuestPet"):
        pet_id = (
            self.db.execute(
                "INSERT INTO pets(type, name, created, exp) VALUES (?, ?, CURRENT_TIMESTAMP, 0)",
                (pet_type, name),
            )
        ).lastrowid
        self.db.execute(
            "INSERT INTO owners(owner_id, pet_id) VALUES (?, ?)",
            (self.user_id, pet_id),
        )
        self.db.execute(
            "UPDATE users SET active_pet_id = ? WHERE id = ?",
            (pet_id, self.user_id),
        )
        self.db.commit()
        return int(pet_id)

    def _add_owned_pet(self, pet_type=10, name="QuestPet"):
        pet_id = (
            self.db.execute(
                "INSERT INTO pets(type, name, created, exp) VALUES (?, ?, CURRENT_TIMESTAMP, 0)",
                (pet_type, name),
            )
        ).lastrowid
        self.db.execute(
            "INSERT INTO owners(owner_id, pet_id) VALUES (?, ?)",
            (self.user_id, pet_id),
        )
        self.db.commit()
        return int(pet_id)

    def _delete_user_data(self, user_id):
        pet_rows = self.db.execute(
            "SELECT pet_id FROM owners WHERE owner_id = ?",
            (int(user_id),),
        ).fetchall()
        pet_ids = [int(row["pet_id"]) for row in pet_rows]

        self.db.execute("DELETE FROM owners WHERE owner_id = ?", (int(user_id),))
        self.db.execute("DELETE FROM user_pet_unlocks WHERE user_id = ?", (int(user_id),))
        if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'user_completed_episodes'"
        ).fetchone():
            self.db.execute(
                "DELETE FROM user_completed_episodes WHERE user_id = ?", (int(user_id),)
            )
        if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'user_quest_progress'"
        ).fetchone():
            self.db.execute(
                "DELETE FROM user_quest_progress WHERE user_id = ?", (int(user_id),)
            )
        self.db.execute("DELETE FROM users WHERE id = ?", (int(user_id),))

        for pet_id in pet_ids:
            still_owned = self.db.execute(
                "SELECT 1 FROM owners WHERE pet_id = ? LIMIT 1", (pet_id,)
            ).fetchone()
            if still_owned is None:
                self.db.execute("DELETE FROM pets WHERE id = ?", (pet_id,))

    def user_id_suffix(self):
        return self.db.execute("SELECT hex(randomblob(4)) AS suffix").fetchone()["suffix"]

    def _sentence_quiz_state(self, *, finished=False, score=0, recorded_completion=False):
        return {
            "quest_id": "garden-adventure",
            "episode_id": "garden-adventure-ep1",
            "seed": 1,
            "current_step": 1 if finished else 0,
            "score": score,
            "finished": finished,
            "recorded_completion": recorded_completion,
            "started_at": "2026-05-29T00:00:00",
            "steps": [
                {
                    "kind": "sentence",
                    "source_index": 0,
                    "sentence_id": "s1",
                    "sentence_text": "one two",
                    "sentence_tokens": [
                        {"index": 0, "text": "one"},
                        {"index": 1, "text": "two"},
                    ],
                    "shuffled_tokens": [
                        {"index": 1, "text": "two"},
                        {"index": 0, "text": "one"},
                    ],
                    "summary_prompt": "one two",
                    "correct_answer": "one two",
                    "correct_answer_translation": "uno dos",
                    "attempts": 0,
                    "awaiting_review": False,
                    "hint_revealed": False,
                    "completed": finished,
                    "first_try_correct": finished,
                    "earned_point": finished,
                    "submitted_answer": "",
                    "step_number": 1,
                }
            ],
        }

    def _complete_episode(self, episode_id="garden-adventure-ep1", quest_id="garden-adventure"):
        self.db.execute(
            "INSERT OR IGNORE INTO user_completed_episodes"
            "(user_id, quest_id, episode_id, completed_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (self.user_id, quest_id, episode_id),
        )
        self.db.commit()

    def _set_line_cooldown(self, quest_line_id, *, remaining_seconds):
        # Ensure the lazily created progress table exists.
        get_quest_cooldown(self.user_id, quest_line_id)
        unlocks_at = datetime.now(timezone.utc) + timedelta(
            seconds=remaining_seconds
        )
        timestamp = unlocks_at.isoformat(timespec="seconds").replace("+00:00", "Z")
        self.db.execute(
            """
            INSERT INTO user_quest_progress
                (user_id, quest_line_id, last_completed_at, next_unlock_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, quest_line_id) DO UPDATE SET
                last_completed_at = excluded.last_completed_at,
                next_unlock_at = excluded.next_unlock_at
            """,
            (self.user_id, quest_line_id, timestamp, timestamp),
        )
        self.db.commit()
        return timestamp

    def _progress_row(self, quest_line_id):
        row = self.db.execute(
            "SELECT last_completed_at, next_unlock_at FROM user_quest_progress "
            "WHERE user_id = ? AND quest_line_id = ?",
            (self.user_id, quest_line_id),
        ).fetchone()
        return dict(row) if row else None

    def _completed_episode_count(self, quest_id="garden-adventure"):
        return self.db.execute(
            "SELECT COUNT(*) AS count FROM user_completed_episodes "
            "WHERE user_id = ? AND quest_id = ?",
            (self.user_id, quest_id),
        ).fetchone()["count"]

    def test_quests_page_renders_for_logged_in_user(self):
        self._login()
        response = self.client.get("/quests")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Quest Board", body)
        self.assertIn("מסע לגן", body)

    def test_locked_quest_shows_available_tag_when_owned_pet_matches(self):
        self._login()
        self._create_active_pet(pet_type=2, name="Unicorn")
        self._add_owned_pet(pet_type=10, name="Bramble")

        response = self.client.get("/quests")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("מסע לגן", body)
        self.assertIn("Available if you switch to Faun", body)
        self.assertIn("quest-badge-available", body)

    def test_quest_page_redirects_without_active_pet(self):
        self._login()
        response = self.client.get("/quest/garden-adventure", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/adopt", response.headers.get("Location", ""))

    def test_quest_page_renders_with_active_pet(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        response = self.client.get("/quest/garden-adventure")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("זרע גזר", body)
        self.assertIn("Bramble", body)

    def test_quest_page_hides_quiz_link_when_episode_has_no_questions(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        from quest_content import load_and_personalize_quest as real_load

        def without_quizzes(*args, **kwargs):
            quest = real_load(*args, **kwargs)
            for episode in quest.get("episodes", []):
                episode["quiz"] = {"questions": []}
            return quest

        with patch(
            "application.load_and_personalize_quest", side_effect=without_quizzes
        ):
            response = self.client.get("/quest/garden-adventure")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(
            "/quiz/garden-adventure/garden-adventure-ep1",
            response.get_data(as_text=True),
        )

        response = self.client.get("/quest/garden-adventure")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "/quiz/garden-adventure/garden-adventure-ep1",
            response.get_data(as_text=True),
        )

    def test_episode_page_hides_quiz_link_when_episode_has_no_questions(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        from quest_content import load_episode_from_quest as real_load

        def without_quiz(*args, **kwargs):
            metadata, episode = real_load(*args, **kwargs)
            episode = dict(episode)
            episode["quiz"] = {"questions": []}
            return metadata, episode

        with patch(
            "application.load_episode_from_quest", side_effect=without_quiz
        ):
            response = self.client.get(
                "/quest/garden-adventure/garden-adventure-ep1"
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(
            "/quiz/garden-adventure/garden-adventure-ep1",
            response.get_data(as_text=True),
        )

        response = self.client.get("/quest/garden-adventure/garden-adventure-ep1")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "/quiz/garden-adventure/garden-adventure-ep1",
            response.get_data(as_text=True),
        )

    def test_episode_vocabulary_follows_learning_language(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        # English learner with Hebrew as the native language: quest targets are
        # authored as Hebrew sense IDs and must resolve to the English side.
        with self.client.session_transaction() as sess:
            sess["language"] = {
                "charcode": "he",
                "dir": "rtl",
                "preferred": 2,
                "learning": 1,
                "learning_charcode": "en",
                "learning_dir": "ltr",
            }

        response = self.client.get("/quest/garden-adventure/garden-adventure-ep1")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("hunger", body)
        self.assertIn("רעב", body)
        self.assertNotIn("#136", body)

    def test_quiz_page_renders_step_wizard(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        response = self.client.get("/quiz/garden-adventure/garden-adventure-ep1")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("quiz-step", body)
        self.assertTrue(
            "data-order-builder" in body or "cloze-input" in body or "quiz-choice-group" in body
        )

    def test_quiz_progress_uses_shared_progress_bar_macro(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")

        state = self._sentence_quiz_state()
        second_step = dict(state["steps"][0])
        second_step["source_index"] = 1
        second_step["sentence_id"] = "s2"
        second_step["sentence_text"] = "three four"
        second_step["step_number"] = 2
        state["steps"].append(second_step)
        state["current_step"] = 1
        with self.client.session_transaction() as sess:
            sess["quiz_wizard:garden-adventure:garden-adventure-ep1"] = state

        response = self.client.get("/quiz/garden-adventure/garden-adventure-ep1")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('class="progressbar"', body)
        self.assertIn("progress-width-50", body)
        self.assertIn('aria-valuenow="50"', body)
        self.assertNotIn("quiz-progress-track", body)
        self.assertNotIn("quiz-progress-fill", body)

    def test_sentence_builder_tokenizer_strips_punctuation(self):
        self.assertEqual(
            _tokenize_sentence_text("Hello, world! The basket."),
            ["Hello", "world", "The", "basket"],
        )

    def test_quiz_hint_and_retry_flow(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")

        with self.client.session_transaction() as sess:
            sess[
                "quiz_wizard:garden-adventure:garden-adventure-ep1"
            ] = self._sentence_quiz_state()

        response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={
                "action": "submit",
                "answer_order": "1,0",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Review Context", body)

        hint_response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "hint"},
            follow_redirects=True,
        )
        self.assertEqual(hint_response.status_code, 200)
        hint_body = hint_response.get_data(as_text=True)
        self.assertIn("Correct answer", hint_body)
        self.assertIn("Retry", hint_body)

    def test_quiz_submission_reaches_summary_screen(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")

        with self.client.session_transaction() as sess:
            sess["quiz_wizard:garden-adventure:garden-adventure-ep1"] = {
                "quest_id": "garden-adventure",
                "episode_id": "garden-adventure-ep1",
                "seed": 1,
                "current_step": 0,
                "score": 0,
                "finished": False,
                "recorded_completion": False,
                "started_at": "2026-05-29T00:00:00",
                "steps": [
                    {
                        "kind": "sentence",
                        "source_index": 0,
                        "sentence_id": "s1",
                        "sentence_text": "one two",
                        "sentence_tokens": [
                            {"index": 0, "text": "one"},
                            {"index": 1, "text": "two"},
                        ],
                        "shuffled_tokens": [
                            {"index": 1, "text": "two"},
                            {"index": 0, "text": "one"},
                        ],
                        "summary_prompt": "one two",
                        "correct_answer": "one two",
                        "correct_answer_translation": "uno dos",
                        "attempts": 0,
                        "awaiting_review": False,
                        "hint_revealed": False,
                        "completed": False,
                        "first_try_correct": False,
                        "earned_point": False,
                        "submitted_answer": "",
                        "step_number": 1,
                    }
                ],
            }

        response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={
                "action": "submit",
                "answer_order": "0,1",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Correct", body)
        self.assertIn("Translation", body)
        self.assertIn("Finish quiz", body)
        self.assertIn("uno dos", body)

        next_response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "next"},
            follow_redirects=True,
        )
        self.assertEqual(next_response.status_code, 200)
        next_body = next_response.get_data(as_text=True)
        self.assertIn("Quiz complete", next_body)
        self.assertIn("1 / 1 points", next_body)

    def test_quiz_finish_awards_xp_and_shows_finish_button(self):
        self._login()
        pet_id = self._create_active_pet(pet_type=10, name="Bramble")
        session_key = "quiz_wizard:garden-adventure:garden-adventure-ep1"
        with self.client.session_transaction() as sess:
            sess[session_key] = self._sentence_quiz_state()

        self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "submit", "answer_order": "0,1"},
            follow_redirects=True,
        )
        self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "next"},
            follow_redirects=True,
        )

        summary = self.client.get("/quiz/garden-adventure/garden-adventure-ep1")
        body = summary.get_data(as_text=True)
        self.assertIn("Quiz complete", body)
        self.assertIn("1 / 1 points", body)
        self.assertIn("+1 XP earned", body)
        self.assertIn("Finish Quiz", body)
        self.assertIn("Restart quiz", body)

        finish_response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "finish"},
            follow_redirects=True,
        )
        self.assertIn("Quiz complete! +1 XP.", finish_response.get_data(as_text=True))
        exp = self.db.execute("SELECT exp FROM pets WHERE id = ?", (pet_id,)).fetchone()["exp"]
        self.assertEqual(1, exp)
        with self.client.session_transaction() as sess:
            self.assertNotIn(session_key, sess)

    def test_quiz_finish_replay_awards_capped_practice_xp(self):
        self._login()
        pet_id = self._create_active_pet(pet_type=10, name="Bramble")
        self.db.execute(
            "INSERT INTO user_completed_episodes(user_id, quest_id, episode_id, completed_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (self.user_id, "garden-adventure", "garden-adventure-ep1"),
        )
        self.db.commit()

        session_key = "quiz_wizard:garden-adventure:garden-adventure-ep1"
        with self.client.session_transaction() as sess:
            sess[session_key] = self._sentence_quiz_state(
                finished=True, score=7, recorded_completion=False
            )

        finish_response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "finish"},
            follow_redirects=True,
        )
        self.assertIn("Practice complete! +2 XP.", finish_response.get_data(as_text=True))
        exp = self.db.execute("SELECT exp FROM pets WHERE id = ?", (pet_id,)).fetchone()["exp"]
        self.assertEqual(2, exp)

    def test_quiz_finish_advances_to_configured_next_episode(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        session_key = "quiz_wizard:garden-adventure:garden-adventure-ep1"
        with self.client.session_transaction() as sess:
            sess[session_key] = self._sentence_quiz_state(finished=True, score=1)

        fake_metadata = {"quest_id": "garden-adventure", "title": "Garden", "locale": "en"}
        fake_episode = {
            "episode_id": "garden-adventure-ep1",
            "has_next": True,
            "next_episode_id": "garden-adventure-ep2",
        }
        with patch(
            "application.load_episode_from_quest",
            return_value=(fake_metadata, fake_episode),
        ):
            response = self.client.post(
                "/quiz/garden-adventure/garden-adventure-ep1/submit",
                data={"action": "finish"},
                follow_redirects=False,
            )
        self.assertEqual(302, response.status_code)
        self.assertTrue(
            response.headers["Location"].endswith("/quest/garden-adventure/garden-adventure-ep2")
        )

    def test_quiz_answer_text_for_reorder_and_count_sequence(self):
        self.assertEqual(
            "Second \u2192 Third \u2192 First",
            _quiz_answer_text(
                {
                    "type": "reorder",
                    "items": ["First", "Second", "Third"],
                    "correct_order": [2, 3, 1],
                }
            ),
        )
        self.assertEqual(
            "one, two",
            _quiz_answer_text(
                {
                    "type": "count_sequence",
                    "options": [["two", "one"], ["one", "two"]],
                    "answer": ["one", "two"],
                }
            ),
        )

    def test_quiz_step_pool_builds_readable_reorder_and_sequence_answers(self):
        reorder_state = _create_quiz_state(
            "quest",
            "episode",
            {
                "quiz": {
                    "questions": [
                        {
                            "type": "reorder",
                            "prompt": "Order the events.",
                            "items": ["First", "Second", "Third"],
                            "correct_order": [2, 3, 1],
                        }
                    ]
                },
                "story_sentence_refs": [],
            },
        )
        reorder_step = reorder_state["steps"][0]
        self.assertEqual("Second \u2192 Third \u2192 First", reorder_step["correct_answer"])
        self.assertTrue(_grade_quiz_step(reorder_step, {"answer_order": "2,3,1"})["correct"])

        sequence_state = _create_quiz_state(
            "quest",
            "episode",
            {
                "quiz": {
                    "questions": [
                        {
                            "type": "count_sequence",
                            "prompt": "Choose the order.",
                            "options": [["two", "one"], ["one", "two"]],
                            "answer": ["one", "two"],
                        }
                    ]
                },
                "story_sentence_refs": [],
            },
        )
        sequence_step = sequence_state["steps"][0]
        self.assertEqual("one, two", sequence_step["correct_answer"])
        self.assertTrue(_grade_quiz_step(sequence_step, {"answer": "1"})["correct"])

    def test_quiz_step_pool_uses_ten_generated_questions_first(self):
        questions = [
            {
                "type": "multiple_choice",
                "prompt": f"Question {index}",
                "options": ["a", "b"],
                "answer": "a",
            }
            for index in range(10)
        ]
        sentences = [
            {"id": f"s{index}", "text": f"Sentence {index}"}
            for index in range(1, 8)
        ]

        state = _create_quiz_state(
            "quest",
            "episode",
            {"quiz": {"questions": questions}, "story_sentence_refs": sentences},
        )

        self.assertEqual(10, len(state["steps"]))
        self.assertEqual(
            10, sum(1 for step in state["steps"] if step["kind"] == "quiz")
        )

    def test_quiz_step_pool_fills_missing_questions_with_sentences(self):
        questions = [
            {
                "type": "multiple_choice",
                "prompt": f"Question {index}",
                "options": ["a", "b"],
                "answer": "a",
            }
            for index in range(4)
        ]
        sentences = [
            {"id": f"s{index}", "text": f"Sentence {index}"}
            for index in range(1, 8)
        ]

        state = _create_quiz_state(
            "quest",
            "episode",
            {"quiz": {"questions": questions}, "story_sentence_refs": sentences},
        )

        self.assertEqual(10, len(state["steps"]))
        self.assertEqual(
            4, sum(1 for step in state["steps"] if step["kind"] == "quiz")
        )
        self.assertEqual(
            6, sum(1 for step in state["steps"] if step["kind"] == "sentence")
        )

    def test_quiz_definition_grades_like_multiple_choice(self):
        state = _create_quiz_state(
            "quest",
            "episode",
            {
                "quiz": {
                    "questions": [
                        {
                            "type": "definition",
                            "prompt": 'Which word means "seed"?',
                            "options": ["זרע", "סל", "גן"],
                            "answer": "זרע",
                        }
                    ]
                },
                "story_sentence_refs": [],
            },
        )
        step = state["steps"][0]

        self.assertEqual("זרע", step["correct_answer"])
        self.assertTrue(_grade_quiz_step(step, {"answer": "זרע"})["correct"])
        self.assertFalse(_grade_quiz_step(step, {"answer": "סל"})["correct"])

    def test_quiz_reorder_accepts_one_based_token_indices(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")

        with self.client.session_transaction() as sess:
            sess["quiz_wizard:garden-adventure:garden-adventure-ep1"] = {
                "quest_id": "garden-adventure",
                "episode_id": "garden-adventure-ep1",
                "seed": 1,
                "current_step": 0,
                "score": 0,
                "finished": False,
                "recorded_completion": False,
                "started_at": "2026-05-29T00:00:00",
                "steps": [
                    {
                        "kind": "quiz",
                        "source_index": 0,
                        "step_type": "reorder",
                        "question": {
                            "type": "reorder",
                            "prompt": "Put the story events in order.",
                            "items": ["First", "Second", "Third"],
                            "correct_order": [2, 3, 1],
                        },
                        "prompt": "Put the story events in order.",
                        "source_sentence": None,
                        "correct_answer": "Second \u2192 Third \u2192 First",
                        "correct_answer_translation": "",
                        "summary_prompt": "Put the story events in order.",
                        "attempts": 0,
                        "awaiting_review": False,
                        "hint_revealed": False,
                        "completed": False,
                        "first_try_correct": False,
                        "earned_point": False,
                        "submitted_answer": "",
                        "step_number": 1,
                    }
                ],
            }

        response = self.client.get("/quiz/garden-adventure/garden-adventure-ep1")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('data-token-index="1"', body)
        self.assertIn('data-token-index="2"', body)
        self.assertIn('data-token-index="3"', body)
        self.assertNotIn('data-token-index="0"', body)

        wrong_response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "submit", "answer_order": "1,2,3"},
            follow_redirects=True,
        )
        self.assertIn("Review Context", wrong_response.get_data(as_text=True))

        hint_response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "hint"},
            follow_redirects=True,
        )
        self.assertIn("Second \u2192 Third \u2192 First", hint_response.get_data(as_text=True))

        self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "retry"},
            follow_redirects=True,
        )
        correct_response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "submit", "answer_order": "2,3,1"},
            follow_redirects=True,
        )
        correct_body = correct_response.get_data(as_text=True)
        self.assertIn("Correct", correct_body)
        self.assertIn("Finish quiz", correct_body)

    def test_quiz_forfeit_clears_state_and_restarts(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")

        with self.client.session_transaction() as sess:
            sess["quiz_wizard:garden-adventure:garden-adventure-ep1"] = {
                "quest_id": "garden-adventure",
                "episode_id": "garden-adventure-ep1",
                "seed": 1,
                "current_step": 0,
                "score": 1,
                "finished": False,
                "recorded_completion": False,
                "started_at": "2026-05-29T00:00:00",
                "steps": [
                    {
                        "kind": "sentence",
                        "source_index": 0,
                        "sentence_id": "s1",
                        "sentence_text": "one two",
                        "sentence_tokens": [
                            {"index": 0, "text": "one"},
                            {"index": 1, "text": "two"},
                        ],
                        "shuffled_tokens": [
                            {"index": 1, "text": "two"},
                            {"index": 0, "text": "one"},
                        ],
                        "summary_prompt": "one two",
                        "correct_answer": "one two",
                        "attempts": 0,
                        "awaiting_review": False,
                        "hint_revealed": False,
                        "completed": False,
                        "first_try_correct": False,
                        "earned_point": False,
                        "submitted_answer": "",
                        "step_number": 1,
                    }
                ],
            }

        response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "forfeit"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("זרע גזר", body)
        self.assertIn("Bramble", body)

        with self.client.session_transaction() as sess:
            self.assertIsNone(sess.get("quiz_wizard:garden-adventure:garden-adventure-ep1"))


    def test_lock_icon_class_matches_state(self):
        self.assertEqual("fal fa-lock", get_lock_icon_class(True))
        self.assertEqual("fal fa-unlock", get_lock_icon_class(False))
        self.assertEqual("fal fa-lock", get_lock_icon_class())

    def test_pass_threshold_resolution_and_comparison(self):
        self.assertEqual(
            0.5,
            resolve_pass_threshold(
                {"pass_threshold": 0.7}, {"pass_threshold": 0.5}
            ),
        )
        self.assertEqual(0.7, resolve_pass_threshold({"pass_threshold": 0.7}, {}))
        self.assertEqual(0.85, resolve_pass_threshold({}, {}))
        self.assertEqual(0.9, resolve_pass_threshold({}, {}, default=0.9))
        self.assertFalse(quiz_attempt_passed(84, 100, 0.85))
        self.assertTrue(quiz_attempt_passed(85, 100, 0.85))
        self.assertFalse(quiz_attempt_passed(0, 0, 0.85))

    def test_failed_quiz_does_not_complete_episode_or_start_cooldown(self):
        self._login()
        pet_id = self._create_active_pet(pet_type=10, name="Bramble")
        session_key = "quiz_wizard:garden-adventure:garden-adventure-ep1"
        with self.client.session_transaction() as sess:
            sess[session_key] = self._sentence_quiz_state(finished=True, score=0)

        response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "finish"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Quiz not passed", body)
        self.assertIn("Pass threshold: 85%", body)
        self.assertIn("Try again", body)

        self.assertEqual(0, self._completed_episode_count())
        self.assertIsNone(self._progress_row("garden-adventure"))
        exp = self.db.execute(
            "SELECT exp FROM pets WHERE id = ?", (pet_id,)
        ).fetchone()["exp"]
        self.assertEqual(0, exp)
        with self.client.session_transaction() as sess:
            self.assertTrue(sess[session_key]["finished"])
            self.assertFalse(sess[session_key]["passed"])

    def test_passing_quiz_records_completion_and_starts_cooldown(self):
        self._login()
        pet_id = self._create_active_pet(pet_type=10, name="Bramble")
        session_key = "quiz_wizard:garden-adventure:garden-adventure-ep1"
        with self.client.session_transaction() as sess:
            sess[session_key] = self._sentence_quiz_state(finished=True, score=1)

        response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "finish"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Quiz complete! +1 XP.", response.get_data(as_text=True))

        self.assertEqual(1, self._completed_episode_count())
        progress = self._progress_row("garden-adventure")
        self.assertIsNotNone(progress)
        remaining = get_quest_cooldown(self.user_id, "garden-adventure")[
            "remaining_seconds"
        ]
        self.assertGreater(remaining, 23 * 3600)
        self.assertLessEqual(remaining, 24 * 3600)
        exp = self.db.execute(
            "SELECT exp FROM pets WHERE id = ?", (pet_id,)
        ).fetchone()["exp"]
        self.assertEqual(1, exp)

    def test_retake_does_not_reset_cooldown_or_duplicate_completion(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        self._complete_episode()
        original_unlock = self._set_line_cooldown(
            "garden-adventure", remaining_seconds=7200
        )

        session_key = "quiz_wizard:garden-adventure:garden-adventure-ep1"
        with self.client.session_transaction() as sess:
            sess[session_key] = self._sentence_quiz_state(finished=True, score=1)

        response = self.client.post(
            "/quiz/garden-adventure/garden-adventure-ep1/submit",
            data={"action": "finish"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Practice complete! +1 XP.", response.get_data(as_text=True))

        self.assertEqual(1, self._completed_episode_count())
        self.assertEqual(original_unlock, self._progress_row("garden-adventure")["next_unlock_at"])

    def test_episode_route_shows_cooldown_lock(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        self._complete_episode("garden-adventure-ep1")
        self._set_line_cooldown("garden-adventure", remaining_seconds=7200)

        fake_metadata = {
            "quest_id": "garden-adventure",
            "quest_line_id": "garden-adventure",
            "title": "Garden",
            "locale": "en",
            "total_episodes": 2,
        }
        fake_episode = {
            "episode_id": "garden-adventure-ep2",
            "previous_episode_id": "garden-adventure-ep1",
            "episode_number": 2,
            "total_episodes": 2,
            "has_previous": True,
            "title": "Episode two",
            "story_sentences": ["This story is still locked."],
        }
        with patch(
            "application.load_episode_from_quest",
            return_value=(fake_metadata, fake_episode),
        ):
            response = self.client.get("/quest/garden-adventure/garden-adventure-ep2")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Episode locked", body)
        self.assertIn("Unlocks in", body)
        self.assertNotIn("This story is still locked.", body)

    def test_quiz_route_redirects_while_cooldown_is_active(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        self._complete_episode("garden-adventure-ep1")
        self._set_line_cooldown("garden-adventure", remaining_seconds=7200)

        fake_metadata = {
            "quest_id": "garden-adventure",
            "quest_line_id": "garden-adventure",
            "title": "Garden",
            "locale": "en",
            "total_episodes": 2,
        }
        fake_episode = {
            "episode_id": "garden-adventure-ep2",
            "previous_episode_id": "garden-adventure-ep1",
            "episode_number": 2,
            "total_episodes": 2,
            "has_previous": True,
            "title": "Episode two",
            "story_sentences": ["This story is still locked."],
            "quiz": {"questions": []},
        }
        with patch(
            "application.load_episode_from_quest",
            return_value=(fake_metadata, fake_episode),
        ):
            response = self.client.get(
                "/quiz/garden-adventure/garden-adventure-ep2",
                follow_redirects=False,
            )
        self.assertEqual(302, response.status_code)
        self.assertTrue(
            response.headers["Location"].endswith(
                "/quest/garden-adventure/garden-adventure-ep2"
            )
        )

    def test_cooldown_boundary_unlocks_after_expiry(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        self._complete_episode("garden-adventure-ep1")
        self._set_line_cooldown("garden-adventure", remaining_seconds=-5)

        fake_metadata = {
            "quest_id": "garden-adventure",
            "quest_line_id": "garden-adventure",
            "title": "Garden",
            "locale": "en",
            "total_episodes": 2,
        }
        fake_episode = {
            "episode_id": "garden-adventure-ep2",
            "previous_episode_id": "garden-adventure-ep1",
            "episode_number": 2,
            "total_episodes": 2,
            "has_previous": True,
            "title": "Episode two",
            "story_sentences": ["The cooldown has finished."],
        }
        with patch(
            "application.load_episode_from_quest",
            return_value=(fake_metadata, fake_episode),
        ):
            response = self.client.get("/quest/garden-adventure/garden-adventure-ep2")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("The cooldown has finished.", body)
        self.assertNotIn("Episode locked", body)

    def test_completed_episodes_stay_replayable_during_cooldown(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        self._complete_episode("garden-adventure-ep1")
        self._set_line_cooldown("garden-adventure", remaining_seconds=7200)

        fake_metadata = {
            "quest_id": "garden-adventure",
            "quest_line_id": "garden-adventure",
            "title": "Garden",
            "locale": "en",
            "total_episodes": 2,
        }
        fake_episode = {
            "episode_id": "garden-adventure-ep1",
            "episode_number": 1,
            "total_episodes": 2,
            "has_next": True,
            "next_episode_id": "garden-adventure-ep2",
            "title": "Episode one",
            "story_sentences": ["A completed story stays open."],
        }
        with patch(
            "application.load_episode_from_quest",
            return_value=(fake_metadata, fake_episode),
        ):
            response = self.client.get("/quest/garden-adventure/garden-adventure-ep1")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "A completed story stays open.", response.get_data(as_text=True)
        )

    def test_admin_bypasses_episode_progression_gate(self):
        self.db.execute(
            "UPDATE users SET roles = 9 WHERE id = ?", (self.user_id,)
        )
        self.db.commit()
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")

        fake_metadata = {
            "quest_id": "garden-adventure",
            "quest_line_id": "garden-adventure",
            "title": "Garden",
            "locale": "en",
            "total_episodes": 2,
        }
        fake_episode = {
            "episode_id": "garden-adventure-ep2",
            "previous_episode_id": "garden-adventure-ep1",
            "episode_number": 2,
            "total_episodes": 2,
            "has_previous": True,
            "title": "Episode two",
            "story_sentences": ["Admins can read ahead."],
        }
        with patch(
            "application.load_episode_from_quest",
            return_value=(fake_metadata, fake_episode),
        ):
            response = self.client.get("/quest/garden-adventure/garden-adventure-ep2")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Admins can read ahead.", response.get_data(as_text=True))

    def test_admin_board_unlocks_quests_for_other_pet_types(self):
        self.db.execute(
            "UPDATE users SET roles = 9 WHERE id = ?", (self.user_id,)
        )
        self.db.commit()
        self._login()
        self._create_active_pet(pet_type=26, name="Cerby")

        response = self.client.get("/quests")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('<a href="/quest/garden-adventure">', body)

    def test_episode_threshold_override_beats_line_threshold(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        session_key = "quiz_wizard:garden-adventure:garden-adventure-ep1"
        state = self._sentence_quiz_state(finished=True, score=1)
        state["steps"].append(dict(state["steps"][0]))
        state["current_step"] = 2
        with self.client.session_transaction() as sess:
            sess[session_key] = state

        fake_metadata = {
            "quest_id": "garden-adventure",
            "quest_line_id": "garden-adventure",
            "title": "Garden",
            "locale": "en",
            "pass_threshold": 0.95,
        }
        fake_episode = {
            "episode_id": "garden-adventure-ep1",
            "pass_threshold": 0.5,
        }
        with patch(
            "application.load_episode_from_quest",
            return_value=(fake_metadata, fake_episode),
        ):
            response = self.client.post(
                "/quiz/garden-adventure/garden-adventure-ep1/submit",
                data={"action": "finish"},
                follow_redirects=False,
            )
        self.assertEqual(302, response.status_code)
        self.assertEqual(1, self._completed_episode_count())

    def test_line_cooldowns_are_independent(self):
        self._login()
        self._set_line_cooldown("garden-adventure", remaining_seconds=3600)
        self.assertGreater(
            get_quest_cooldown(self.user_id, "garden-adventure")[
                "remaining_seconds"
            ],
            0,
        )
        self.assertEqual(
            0,
            get_quest_cooldown(self.user_id, "another-adventure")[
                "remaining_seconds"
            ],
        )

    def test_unlock_state_reports_first_episode_available(self):
        self._login()
        from flask import session as flask_session

        with app.test_request_context():
            flask_session["user_id"] = self.user_id
            state = get_episode_unlock_state(
                self.user_id,
                {"quest_id": "garden-adventure", "quest_line_id": "garden-adventure"},
                {"episode_id": "garden-adventure-ep1"},
            )
        self.assertTrue(state["unlocked"])
        self.assertIsNone(state["reason"])

    def test_quests_board_groups_by_animal_with_progress_and_cooldown(self):
        self._login()
        self._create_active_pet(pet_type=10, name="Bramble")
        base = {
            "quest_id": "garden-adventure",
            "quest_line_id": "garden-adventure",
            "summary": "A garden story.",
            "allowed_pet_type_ids": [10],
            "allowed_pet_label": "Faun",
            "animal_id": 10,
            "animal_name": "Faun",
            "animal_image": "",
            "state": "available",
            "switchable": False,
            "lock_reason_label": "",
            "next_episode_title": "Episode three",
            "locked": False,
            "lock_icon_class": "fal fa-unlock",
        }
        entries = [
            {
                **base,
                "title": "Garden Adventure",
                "episode_count": 3,
                "completed_count": 2,
                "progress_percent": 67,
                "next_episode_id": "garden-adventure-ep3",
                "cooldown_remaining_seconds": 4800,
                "cooldown_label": "1h 20m",
                "next_unlock_at": "2026-12-09T12:00:00Z",
                "availability": "cooldown",
                "locked": True,
                "lock_icon_class": "fal fa-lock",
            },
            {
                **base,
                "quest_id": "dragon-quest",
                "quest_line_id": "dragon-quest",
                "title": "Dragon Quest",
                "allowed_pet_type_ids": [1],
                "allowed_pet_label": "Dragon",
                "animal_id": 1,
                "animal_name": "Dragon",
                "episode_count": 2,
                "completed_count": 2,
                "progress_percent": 100,
                "next_episode_id": None,
                "next_episode_title": None,
                "cooldown_remaining_seconds": 0,
                "cooldown_label": "",
                "next_unlock_at": None,
                "availability": "complete",
            },
        ]
        with patch(
            "application.get_quest_board_entries", return_value=entries
        ):
            response = self.client.get("/quests")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("Faun", body)
        self.assertIn("Dragon", body)
        self.assertIn("Garden Adventure", body)
        self.assertIn("Dragon Quest", body)
        self.assertIn("2 / 3", body)
        self.assertIn("Unlocks in 1h 20m", body)
        self.assertIn("2 / 2", body)
        self.assertIn('class="progressbar"', body)
        self.assertIn("progress-width-67", body)
        self.assertIn("progress-width-100", body)
        self.assertIn('<a href="/quest/dragon-quest">Dragon Quest</a>', body)
        self.assertIn("fal fa-lock", body)
        self.assertIn("fal fa-unlock", body)


if __name__ == "__main__":
    unittest.main()
