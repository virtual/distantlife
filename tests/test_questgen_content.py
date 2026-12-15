from __future__ import annotations

import errno
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydantic import ValidationError

from questgen import locks
from questgen.config import load_config
from questgen.content import (
    StaleContentError,
    episode_content_hash,
    file_content_hash,
    line_content_hash,
    load_bundle,
    save_episode,
    save_line,
    serialize_episode,
    serialize_line,
)
from questgen.locks import LockError, episode_lock
from questgen.schemas import (
    Episode,
    Line,
    MultipleChoiceQuestion,
    ReorderQuestion,
    authoring_json_schemas,
)
from questgen.store import read_json, write_json

FIXTURE_LINE = (
    Path(__file__).parent
    / "fixtures"
    / "questgen"
    / "content"
    / "quest-lines"
    / "garden-adventure"
)


class AuthoringSchemaTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)

    def tearDown(self):
        self._temp.cleanup()

    def test_fixture_bundle_loads(self):
        bundle = load_bundle(FIXTURE_LINE)

        self.assertEqual("garden-adventure", bundle.line.quest_line_id)
        self.assertEqual(
            ["garden-adventure-ep01", "garden-adventure-ep02"],
            bundle.line.episode_order,
        )
        self.assertEqual(2, len(bundle.episodes))
        self.assertEqual(
            "garden-adventure-ep02",
            bundle.episodes["garden-adventure-ep02"].episode_id,
        )

    def test_line_and_episode_round_trip_without_data_loss(self):
        bundle = load_bundle(FIXTURE_LINE)

        line_again = Line.model_validate(serialize_line(bundle.line))
        self.assertEqual(bundle.line, line_again)

        for episode in bundle.episodes.values():
            self.assertEqual(episode, Episode.model_validate(serialize_episode(episode)))

    def test_save_and_reload_round_trip(self):
        bundle = load_bundle(FIXTURE_LINE)
        line_path = self.root / "line.json"
        episode_path = self.root / "episode.json"

        save_line(bundle.line, line_path)
        save_episode(bundle.episodes["garden-adventure-ep01"], episode_path)

        self.assertEqual(bundle.line, Line.model_validate(read_json(line_path)))
        self.assertEqual(
            bundle.episodes["garden-adventure-ep01"],
            Episode.model_validate(read_json(episode_path)),
        )

    def test_unknown_fields_are_rejected(self):
        raw_line = serialize_line(load_bundle(FIXTURE_LINE).line)
        raw_line["unexpected"] = True

        with self.assertRaises(ValidationError):
            Line.model_validate(raw_line)

    def test_pass_threshold_bounds_and_serialization(self):
        bundle = load_bundle(FIXTURE_LINE)

        raw_line = serialize_line(bundle.line)
        self.assertNotIn("pass_threshold", raw_line)
        raw_line["pass_threshold"] = 0.9
        self.assertEqual(0.9, Line.model_validate(raw_line).pass_threshold)
        for invalid in (-0.1, 1.1):
            raw_line["pass_threshold"] = invalid
            with self.assertRaises(ValidationError):
                Line.model_validate(raw_line)

        raw_episode = serialize_episode(bundle.episodes["garden-adventure-ep01"])
        self.assertNotIn("pass_threshold", raw_episode)
        raw_episode["pass_threshold"] = 0.5
        self.assertEqual(
            0.5, Episode.model_validate(raw_episode).pass_threshold
        )
        raw_episode["pass_threshold"] = 1.5
        with self.assertRaises(ValidationError):
            Episode.model_validate(raw_episode)

    def test_multiple_choice_answer_must_be_an_option(self):
        with self.assertRaises(ValidationError):
            MultipleChoiceQuestion(
                type="multiple_choice",
                prompt="Pick one.",
                options=["a", "b"],
                answer="c",
            )

    def test_reorder_correct_order_must_be_complete(self):
        with self.assertRaises(ValidationError):
            ReorderQuestion(
                type="reorder",
                prompt="Order the words.",
                items=["a", "b", "c"],
                correct_order=[1, 2],
            )

    def test_json_schemas_cover_both_documents_and_question_types(self):
        schemas = authoring_json_schemas()

        self.assertEqual({"line", "episode"}, set(schemas))
        self.assertEqual("Line", schemas["line"]["title"])
        self.assertEqual("Episode", schemas["episode"]["title"])
        question = schemas["episode"]["$defs"]["Quiz"]["properties"]["questions"]["items"]
        self.assertEqual(
            {"cloze", "multiple_choice", "definition", "reorder", "count_sequence"},
            set(question["discriminator"]["mapping"]),
        )

    def test_content_hash_changes_when_text_changes(self):
        bundle = load_bundle(FIXTURE_LINE)
        line = bundle.line.model_copy(deep=True)
        before = line_content_hash(line)

        line.locales.en.summary = "A different summary."

        self.assertNotEqual(before, line_content_hash(line))

    def test_content_hash_changes_when_episode_text_changes(self):
        bundle = load_bundle(FIXTURE_LINE)
        episode = bundle.episodes["garden-adventure-ep01"].model_copy(deep=True)
        before = episode_content_hash(episode)

        episode.sentences[0].variants.en.male = "A different sentence."

        self.assertNotEqual(before, episode_content_hash(episode))

    def test_atomic_write_failure_keeps_original_file(self):
        path = self.root / "line.json"
        bundle = load_bundle(FIXTURE_LINE)
        save_line(bundle.line, path)
        original = path.read_text(encoding="utf-8")

        with mock.patch("questgen.store.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                save_line(bundle.line, path)

        self.assertEqual(original, path.read_text(encoding="utf-8"))
        leftovers = [item.name for item in self.root.iterdir() if item.name.startswith(".")]
        self.assertEqual([], leftovers)

    def test_save_rejects_a_stale_expected_hash(self):
        path = self.root / "line.json"
        bundle = load_bundle(FIXTURE_LINE)
        save_line(bundle.line, path)
        expected = file_content_hash(path)

        external = serialize_line(bundle.line)
        external["theme"] = "flowers"
        write_json(path, external)

        with self.assertRaises(StaleContentError) as caught:
            save_line(bundle.line, path, expected_hash=expected)

        self.assertIn("content changed", str(caught.exception))
        self.assertEqual("flowers", read_json(path)["theme"])

    def test_save_accepts_a_matching_expected_hash(self):
        path = self.root / "line.json"
        bundle = load_bundle(FIXTURE_LINE)
        first = save_line(bundle.line, path)

        second = save_line(bundle.line, path, expected_hash=first)

        self.assertEqual(first, second)


class EpisodeLockTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.config = load_config(
            root=self.root,
            environ={"QUESTGEN_LOCKS_DIR": str(self.root / "locks")},
        )

    def tearDown(self):
        self._temp.cleanup()

    def test_second_acquisition_fails_while_held(self):
        with episode_lock(self.config, "garden-adventure-ep01"):
            with self.assertRaises(LockError):
                with episode_lock(self.config, "garden-adventure-ep01"):
                    pass

    def test_lock_is_reusable_after_release(self):
        with episode_lock(self.config, "garden-adventure-ep01"):
            pass
        with episode_lock(self.config, "garden-adventure-ep01"):
            pass

    def test_lock_file_is_created_under_configured_directory(self):
        with episode_lock(self.config, "garden-adventure-ep01"):
            self.assertTrue((self.root / "locks" / "garden-adventure-ep01.lock").is_file())

    def test_windows_backend_enforces_exclusive_lock(self):
        class FakeMsvcrt:
            LK_LOCK = 1
            LK_NBLCK = 2
            LK_UNLCK = 3

            def __init__(self):
                self.locked = False

            def locking(self, fileno, mode, nbytes):
                if mode == self.LK_UNLCK:
                    if not self.locked:
                        raise OSError(errno.EACCES, "not locked")
                    self.locked = False
                    return
                if self.locked:
                    raise OSError(errno.EACCES, "already locked")
                self.locked = True

        fake = FakeMsvcrt()
        path = self.root / "locks" / "windows.lock"
        with mock.patch.object(locks, "fcntl", None):
            with mock.patch.object(locks, "msvcrt", fake):
                with locks.file_lock(path):
                    with self.assertRaises(LockError):
                        with locks.file_lock(path):
                            pass
                with locks.file_lock(path):
                    pass


class FixtureIntegrityTestCase(unittest.TestCase):
    def test_fixture_uses_dash_case_and_stable_sentence_keys(self):
        bundle = load_bundle(FIXTURE_LINE)

        self.assertRegex(bundle.line.quest_line_id, r"^[a-z0-9]+(-[a-z0-9]+)*$")
        for episode in bundle.episodes.values():
            self.assertRegex(episode.episode_id, r"^[a-z0-9]+(-[a-z0-9]+)*$")
            keys = [sentence.key for sentence in episode.sentences]
            self.assertEqual(keys, [f"s{index}" for index in range(1, len(keys) + 1)])

    def test_fixture_json_is_utf8_and_ends_with_newline(self):
        for path in FIXTURE_LINE.rglob("*.json"):
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.endswith("\n"), path)
            json.loads(text)


if __name__ == "__main__":
    unittest.main()
