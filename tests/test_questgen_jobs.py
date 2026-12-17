from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from questgen.jobs import ActiveJobExists, JobStore, JobStoreError


class JobStoreTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.path = Path(self._temp.name) / "jobs.db"
        self.store = JobStore(self.path)

    def tearDown(self):
        self._temp.cleanup()

    def test_enqueue_and_get_round_trip(self):
        job = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
            payload={"force": True, "max_attempts": 2},
        )

        loaded = self.store.get(job.id)

        self.assertIsNotNone(loaded)
        self.assertEqual("queued", loaded.state)
        self.assertEqual(0, loaded.progress)
        self.assertEqual({"force": True, "max_attempts": 2}, loaded.payload)
        self.assertEqual("garden-adventure/garden-adventure-ep01", loaded.scope_key)
        self.assertEqual(0, loaded.attempts)

    def test_rejects_a_second_active_episode_job(self):
        self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )

        with self.assertRaises(ActiveJobExists):
            self.store.enqueue(
                kind="hebrew",
                line_id="garden-adventure",
                episode_id="garden-adventure-ep01",
            )

    def test_rejects_a_second_active_summary_job(self):
        self.store.enqueue(kind="summary", line_id="garden-adventure", locale="en")

        with self.assertRaises(ActiveJobExists):
            self.store.enqueue(kind="summary", line_id="garden-adventure", locale="he")

    def test_episode_and_summary_jobs_have_separate_scopes(self):
        episode = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        summary = self.store.enqueue(
            kind="summary",
            line_id="garden-adventure",
            locale="en",
        )

        self.assertNotEqual(episode.scope_key, summary.scope_key)

    def test_allows_a_new_job_after_the_previous_one_finished(self):
        first = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        claimed = self.store.claim_next()
        self.store.complete(claimed.id)

        second = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )

        self.assertNotEqual(first.id, second.id)
        self.assertEqual("queued", second.state)

    def test_claim_marks_running_and_counts_attempts(self):
        queued = self.store.enqueue(
            kind="hebrew",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )

        claimed = self.store.claim_next()

        self.assertIsNotNone(claimed)
        self.assertEqual(queued.id, claimed.id)
        self.assertEqual("running", claimed.state)
        self.assertEqual(1, claimed.attempts)
        self.assertIsNotNone(claimed.started_at)
        self.assertIsNotNone(claimed.heartbeat_at)

    def test_claim_respects_the_concurrency_limit(self):
        self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        self.store.enqueue(
            kind="hebrew",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep02",
        )

        first = self.store.claim_next(max_concurrency=1)
        second = self.store.claim_next(max_concurrency=1)

        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(1, self.store.count(state="running"))
        self.assertEqual(1, self.store.count(state="queued"))

    def test_heartbeat_updates_progress_and_message(self):
        job = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        self.store.claim_next()

        self.store.heartbeat(job.id, progress=40, message="translating")

        updated = self.store.get(job.id)
        self.assertEqual(40, updated.progress)
        self.assertEqual("translating", updated.message)

    def test_heartbeat_rejects_out_of_range_progress(self):
        job = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        self.store.claim_next()

        with self.assertRaises(JobStoreError):
            self.store.heartbeat(job.id, progress=101)

    def test_complete_and_fail_transitions(self):
        first = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        second = self.store.enqueue(
            kind="hebrew",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep02",
        )
        claimed = self.store.claim_next()
        self.store.complete(claimed.id, message="all done")
        self.assertEqual("done", self.store.get(first.id).state)
        self.assertEqual(100, self.store.get(first.id).progress)
        self.assertEqual("all done", self.store.get(first.id).message)

        claimed_second = self.store.claim_next()
        self.assertEqual(second.id, claimed_second.id)
        self.store.fail(claimed_second.id, "boom")
        failed = self.store.get(second.id)
        self.assertEqual("failed", failed.state)
        self.assertEqual("boom", failed.error)

    def test_cancel_queued_job(self):
        job = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )

        cancelled = self.store.cancel(job.id)

        self.assertEqual("cancelled", cancelled.state)
        self.assertIsNone(self.store.claim_next())

    def test_cancel_running_job_requests_stop(self):
        job = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        self.store.claim_next()

        running = self.store.cancel(job.id)

        self.assertEqual("running", running.state)
        self.assertTrue(running.cancel_requested)
        self.assertTrue(self.store.is_cancel_requested(job.id))

        self.store.mark_cancelled(job.id)
        self.assertEqual("cancelled", self.store.get(job.id).state)

    def test_recover_stale_running_jobs_only(self):
        stale = self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        fresh = self.store.enqueue(
            kind="hebrew",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep02",
        )
        queued = self.store.enqueue(
            kind="quiz",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep03",
        )
        self.store.claim_next()
        self.store.claim_next(max_concurrency=2)

        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute(
                "UPDATE quest_generation_jobs SET heartbeat_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00Z", stale.id),
            )
            connection.commit()

        recovered = self.store.recover_stale(stale_after_seconds=60)

        self.assertEqual(1, recovered)
        self.assertEqual("failed", self.store.get(stale.id).state)
        self.assertIn("worker stopped", self.store.get(stale.id).error)
        self.assertEqual("running", self.store.get(fresh.id).state)
        self.assertEqual("queued", self.store.get(queued.id).state)

    def test_list_jobs_filters_and_orders(self):
        self.store.enqueue(
            kind="english",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep01",
        )
        second = self.store.enqueue(
            kind="hebrew",
            line_id="garden-adventure",
            episode_id="garden-adventure-ep02",
        )
        self.store.cancel(second.id)

        self.assertEqual(
            [second.id],
            [job.id for job in self.store.list_jobs(state="cancelled")],
        )
        self.assertEqual(
            2,
            len(self.store.list_jobs(line_id="garden-adventure")),
        )

    def test_requires_an_episode_for_episode_jobs(self):
        with self.assertRaises(JobStoreError):
            self.store.enqueue(kind="english", line_id="garden-adventure")

    def test_rejects_unknown_kinds(self):
        with self.assertRaises(JobStoreError):
            self.store.enqueue(
                kind="video",
                line_id="garden-adventure",
                episode_id="garden-adventure-ep01",
            )

    def test_rejects_an_in_memory_database(self):
        with self.assertRaises(JobStoreError):
            JobStore(":memory:")

    def test_uses_the_portable_rollback_journal(self):
        # WAL fails on WSL /mnt drive mounts, so the queue must not force it.
        connection = sqlite3.connect(self.path)
        try:
            mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            connection.close()

        self.assertEqual("delete", str(mode).lower())


if __name__ == "__main__":
    unittest.main()
