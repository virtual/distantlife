from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from questgen.cli import cli
from questgen.config import load_config
from questgen.content import load_bundle
from questgen.jobs import JobStore
from questgen.store import read_json
from questgen.testing import FakeLLMClient
from questgen.worker import JobExecutionError, Worker
from tests.questgen_vocab_support import create_vocabulary_db
from tests.test_questgen_english_cli import VALID_DRAFT as ENGLISH_DRAFT
from tests.test_questgen_hebrew import HEBREW_RESPONSES
from tests.test_questgen_quiz import EN_QUESTIONS, HE_QUESTIONS
from tests.test_questgen_summary import EN_SUMMARY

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
EPISODE_ONE = "episodes/garden-adventure-ep01.json"
EPISODE_TWO = "episodes/garden-adventure-ep02.json"
LINE_ID = "garden-adventure"
EPISODE_ID = "garden-adventure-ep01"


class WorkerTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.content_dir = self.root / "content"
        self.line_dir = self.content_dir / "quest-lines" / LINE_ID
        import shutil

        shutil.copytree(FIXTURE_LINE, self.line_dir)
        self.db_path = create_vocabulary_db(self.root / "vocab.db")
        self.config = load_config(
            root=self.root,
            environ={
                "QUESTGEN_CONTENT_DIR": str(self.content_dir),
                "QUESTGEN_DB_PATH": str(self.db_path),
                "QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts"),
                "QUESTGEN_LOCKS_DIR": str(self.root / "locks"),
                "QUESTGEN_RUNS_DIR": str(self.root / "runs"),
            },
        )
        self.store = JobStore(self.root / "jobs.db")
        self.events: list[tuple[str, int, str]] = []

    def tearDown(self):
        self._temp.cleanup()

    def worker(self, client: FakeLLMClient, **kwargs) -> Worker:
        def on_event(event: str, job, message: str) -> None:
            self.events.append((event, job.id, message))

        return Worker(
            self.config,
            store=self.store,
            client_factory=lambda config: client,
            poll_interval=0.01,
            on_event=on_event,
            **kwargs,
        )

    def enqueue(self, kind: str, *, episode_id: str = EPISODE_ID, **kwargs):
        return self.store.enqueue(
            kind=kind,
            line_id=LINE_ID,
            episode_id=episode_id,
            **kwargs,
        )

    def episode(self, episode_id: str = EPISODE_ID):
        return load_bundle(self.line_dir).episodes[episode_id]

    def test_runs_english_job_and_saves_a_draft(self):
        client = FakeLLMClient(responses=[ENGLISH_DRAFT])
        job = self.enqueue("english", payload={"force": True})
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("done", finished.state)
        self.assertEqual(100, finished.progress)
        episode = self.episode()
        self.assertEqual("generated", episode.review.english)
        self.assertEqual(3, len(episode.sentences))
        self.assertEqual(1, len(client.calls))
        self.assertEqual(("started", job.id, "starting english"), self.events[0])
        self.assertEqual(("done", job.id, finished.message), self.events[-1])

    def test_runs_hebrew_job_and_saves_translations(self):
        client = FakeLLMClient(responses=list(HEBREW_RESPONSES))
        self.enqueue("hebrew")
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("done", finished.state)
        episode = self.episode()
        self.assertEqual("generated", episode.review.hebrew)
        self.assertEqual(
            "הוא לקח סל לגן.",
            episode.sentences[1].variants.he.male,
        )
        self.assertEqual(3, len(client.calls))

    def test_runs_summary_job_and_saves_both_locales(self):
        self._approve_episode(EPISODE_ONE)
        self._approve_episode(EPISODE_TWO)
        client = FakeLLMClient(responses=[{"summary": EN_SUMMARY}])
        self.store.enqueue(
            kind="summary",
            line_id=LINE_ID,
            locale="en",
            payload={"force": True},
        )
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("done", finished.state)
        line = load_bundle(self.line_dir).line
        self.assertEqual(EN_SUMMARY, line.locales.en.summary)
        self.assertEqual("generated", line.review.summary)
        self.assertEqual(1, len(client.calls))

    def test_runs_quiz_job_for_both_locales(self):
        client = FakeLLMClient(
            responses=[
                {"questions": EN_QUESTIONS},
                {"questions": HE_QUESTIONS},
            ]
        )
        self.enqueue(
            "quiz",
            locale="both",
            payload={"building_steps": 4, "force": True},
        )
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("done", finished.state)
        episode = self.episode()
        self.assertEqual(4, episode.quizzes.en.sentence_building_steps)
        self.assertEqual(4, episode.quizzes.he.sentence_building_steps)
        self.assertEqual("generated", episode.review.quiz.en)
        self.assertEqual("generated", episode.review.quiz.he)

    def test_failed_generation_marks_the_job_failed_and_leaves_content(self):
        before = read_json(self.line_dir / EPISODE_ONE)
        bad = dict(EN_QUESTIONS[0])
        bad["answer"] = "basket"
        bad["accepted_answers"] = ["basket"]
        bad["options"] = ["basket", "garden"]
        client = FakeLLMClient(responses=[{"questions": [bad]}] * 3)
        self.enqueue(
            "quiz",
            locale="en",
            payload={"max_attempts": 1, "force": True},
        )
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("failed", finished.state)
        self.assertIn("cloze_answer_not_in_sentence", finished.error)
        self.assertEqual(before, read_json(self.line_dir / EPISODE_ONE))
        self.assertEqual("failed", self.events[-1][0])

    def test_unexpected_errors_are_captured_without_killing_the_worker(self):
        client = FakeLLMClient(responses=[])
        self.enqueue("english", payload={"force": True})
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("failed", finished.state)
        self.assertIn("AssertionError", finished.error)

    def test_unknown_episode_fails_before_calling_a_model(self):
        client = FakeLLMClient(responses=[])
        self.store.enqueue(
            kind="quiz",
            line_id=LINE_ID,
            episode_id="garden-adventure-ep99",
            locale="en",
        )
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("failed", finished.state)
        self.assertIn("episode not found", finished.error)
        self.assertEqual([], client.calls)

    def test_cancelled_job_is_not_dispatched(self):
        client = FakeLLMClient(responses=[])
        self.enqueue("english")
        claimed = self.store.claim_next()
        self.store.cancel(claimed.id)
        worker = self.worker(client)

        finished = worker.execute(claimed)

        self.assertEqual("cancelled", finished.state)
        self.assertEqual([], client.calls)
        self.assertEqual("cancelled", self.events[-1][0])

    def test_approved_english_requires_force(self):
        self._set_review(EPISODE_ONE, "english", "approved")
        before = read_json(self.line_dir / EPISODE_ONE)
        client = FakeLLMClient(responses=[])
        self.enqueue("english")
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("failed", finished.state)
        self.assertIn("Replace", finished.error)
        self.assertEqual([], client.calls)
        self.assertEqual(before, read_json(self.line_dir / EPISODE_ONE))

    def test_force_replaces_an_approved_english_draft(self):
        self._set_review(EPISODE_ONE, "english", "approved")
        client = FakeLLMClient(responses=[ENGLISH_DRAFT])
        self.enqueue("english", payload={"force": True})
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("done", finished.state)
        self.assertEqual("generated", self.episode().review.english)

    def test_rejects_unapproved_english_for_hebrew_job(self):
        self._set_review(EPISODE_ONE, "english", "generated")
        client = FakeLLMClient(responses=[])
        self.enqueue("hebrew")
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("failed", finished.state)
        self.assertIn("English must be approved", finished.error)
        self.assertEqual([], client.calls)

    def test_run_once_processes_one_job_and_returns(self):
        client = FakeLLMClient(responses=[ENGLISH_DRAFT])
        first = self.enqueue("english", payload={"force": True})
        self.enqueue("english", episode_id="garden-adventure-ep02")
        worker = self.worker(client)

        worker.run(once=True)

        self.assertEqual("done", self.store.get(first.id).state)
        self.assertEqual(1, self.store.count(state="done"))
        self.assertEqual(1, self.store.count(state="queued"))

    def test_run_exits_when_the_stop_event_is_set(self):
        stop_event = threading.Event()
        stop_event.set()
        client = FakeLLMClient(responses=[])
        job = self.enqueue("english")
        worker = self.worker(client)

        worker.run(stop_event=stop_event)

        self.assertEqual("queued", self.store.get(job.id).state)
        self.assertEqual([], client.calls)

    def test_recover_stale_runs_on_startup(self):
        job = self.enqueue("english")
        claimed = self.store.claim_next()
        self.assertEqual("running", claimed.state)
        with closing(sqlite3.connect(self.root / "jobs.db")) as connection:
            connection.execute(
                "UPDATE quest_generation_jobs SET heartbeat_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00Z", job.id),
            )
            connection.commit()
        client = FakeLLMClient(responses=[])
        worker = self.worker(client, stale_after_seconds=60)

        worker.run(once=True)

        self.assertEqual("failed", self.store.get(job.id).state)
        self.assertIn("worker stopped", self.store.get(job.id).error)
        self.assertEqual([], client.calls)

    def test_building_steps_must_be_in_range(self):
        client = FakeLLMClient(responses=[])
        self.enqueue(
            "quiz",
            locale="en",
            payload={"building_steps": 11, "force": True},
        )
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("failed", finished.state)
        self.assertIn("building_steps", finished.error)
        self.assertEqual([], client.calls)

    def test_locale_validation_rejects_unknown_values(self):
        client = FakeLLMClient(responses=[])
        self.enqueue("quiz", locale="fr", payload={"force": True})
        worker = self.worker(client)

        finished = worker.process_one()

        self.assertEqual("failed", finished.state)
        self.assertIn("unsupported locale", finished.error)

    def _approve_episode(self, filename: str) -> None:
        path = self.line_dir / filename
        episode = read_json(path)
        episode["review"]["english"] = "approved"
        from questgen.store import write_json

        write_json(path, episode)

    def _set_review(self, filename: str, locale: str, status: str) -> None:
        path = self.line_dir / filename
        episode = read_json(path)
        episode["review"][locale] = status
        from questgen.store import write_json

        write_json(path, episode)


class WorkerCliTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.content_dir = self.root / "content"
        self.line_dir = self.content_dir / "quest-lines" / LINE_ID
        import shutil

        shutil.copytree(FIXTURE_LINE, self.line_dir)
        self.db_path = create_vocabulary_db(self.root / "app.db")
        self.env = {
            "QUESTGEN_CONTENT_DIR": str(self.content_dir),
            "QUESTGEN_DB_PATH": str(self.db_path),
            "QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts"),
            "QUESTGEN_LOCKS_DIR": str(self.root / "locks"),
            "QUESTGEN_RUNS_DIR": str(self.root / "runs"),
        }
        self.runner = CliRunner()

    def tearDown(self):
        self._temp.cleanup()

    def test_once_with_an_empty_queue(self):
        result = self.runner.invoke(cli, ["worker", "--once"], env=self.env)

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("no queued jobs", result.output)

    def test_once_processes_a_job_that_fails_before_generation(self):
        store = JobStore(self.db_path)
        store.enqueue(
            kind="quiz",
            line_id=LINE_ID,
            episode_id="garden-adventure-ep99",
            locale="en",
        )

        with mock.patch("questgen.cli.client_from_config"):
            result = self.runner.invoke(cli, ["worker", "--once"], env=self.env)

        self.assertEqual(1, result.exit_code)
        self.assertIn("episode not found", result.output)

    def test_once_fails_a_job_whose_content_is_missing(self):
        store = JobStore(self.db_path)
        store.enqueue(
            kind="quiz",
            line_id="missing-line",
            episode_id="missing-episode",
            locale="en",
        )

        with mock.patch("questgen.cli.client_from_config"):
            result = self.runner.invoke(cli, ["worker", "--once"], env=self.env)

        self.assertEqual(1, result.exit_code)
        self.assertIn("quest line not found", result.output)

    def test_utf8_console_reconfiguration_handles_hebrew_messages(self):
        from questgen import cli as cli_module

        class Stream:
            def __init__(self, encoding):
                self.encoding = encoding
                self.calls = []

            def reconfigure(self, **kwargs):
                self.calls.append(kwargs)

        legacy = Stream("cp949")
        legacy_err = Stream("cp949")
        with mock.patch.object(cli_module.sys, "stdout", legacy), mock.patch.object(
            cli_module.sys, "stderr", legacy_err
        ):
            cli_module._use_utf8_console()

        self.assertEqual(
            [{"encoding": "utf-8", "errors": "backslashreplace"}], legacy.calls
        )
        self.assertEqual(
            [{"encoding": "utf-8", "errors": "backslashreplace"}], legacy_err.calls
        )

    def test_utf8_console_leaves_utf8_streams_alone(self):
        from questgen import cli as cli_module

        class Stream:
            encoding = "utf-8"

            def reconfigure(self, **kwargs):  # pragma: no cover - must not run
                raise AssertionError("utf-8 streams should not be reconfigured")

        with mock.patch.object(cli_module.sys, "stdout", Stream()), mock.patch.object(
            cli_module.sys, "stderr", Stream()
        ):
            cli_module._use_utf8_console()


class JobExecutionErrorTestCase(unittest.TestCase):
    def test_is_a_runtime_error(self):
        self.assertTrue(issubclass(JobExecutionError, RuntimeError))


if __name__ == "__main__":
    unittest.main()
