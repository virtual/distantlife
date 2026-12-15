"""Background worker that executes quest generation jobs.

The worker intentionally performs one job at a time by default, matching a
single local GPU.  Generation tasks never write to disk; content is saved only
after the task succeeds, so a failed or cancelled job leaves the authoring tree
untouched.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from questgen.client import LLMClient, LLMError, client_from_config
from questgen.config import Config
from questgen.content import (
    ContentError,
    StaleContentError,
    file_content_hash,
    load_bundle,
    resolve_line_dir,
    save_episode,
    save_line,
)
from questgen.jobs import Job, JobStore
from questgen.locks import episode_lock, file_lock
from questgen.tasks.english import (
    EnglishGenerationError,
    apply_english_generation,
    generate_english,
)
from questgen.tasks.hebrew import (
    HebrewTranslationError,
    apply_hebrew_translation,
    translate_hebrew,
)
from questgen.tasks.quiz import (
    MAX_BUILDING_STEPS,
    QuizGenerationError,
    apply_quiz_generation,
    generate_quiz,
)
from questgen.tasks.summary import (
    SUPPORTED_LOCALES,
    SummaryGenerationError,
    apply_summary_generation,
    generate_summary,
)
from questgen.validate import format_validation_report
from questgen.vocabulary import build_vocabulary_resolver, resolve_targets


class JobExecutionError(RuntimeError):
    """Raised when a job cannot run with the current content."""


ClientFactory = Callable[[Config], LLMClient]
EventCallback = Callable[[str, Job, str], None]


class Worker:
    def __init__(
        self,
        config: Config,
        *,
        store: JobStore | None = None,
        client_factory: ClientFactory = client_from_config,
        poll_interval: float = 1.0,
        stale_after_seconds: int = 300,
        max_concurrency: int = 1,
        on_event: EventCallback | None = None,
    ) -> None:
        self.config = config
        self.store = store or JobStore(config.resolve(config.paths.db))
        self.client_factory = client_factory
        self.poll_interval = max(0.05, poll_interval)
        self.stale_after_seconds = stale_after_seconds
        self.max_concurrency = max(1, max_concurrency)
        self.on_event = on_event
        self._stop_event: threading.Event | None = None

    def run(
        self,
        *,
        once: bool = False,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._stop_event = stop_event
        self.store.recover_stale(stale_after_seconds=self.stale_after_seconds)

        while True:
            if stop_event is not None and stop_event.is_set():
                return
            job = self.process_one()
            if job is None:
                if once:
                    return
                if stop_event is not None:
                    stop_event.wait(self.poll_interval)
                else:
                    time.sleep(self.poll_interval)
                continue
            if once:
                return

    def process_one(self) -> Job | None:
        job = self.store.claim_next(max_concurrency=self.max_concurrency)
        if job is None:
            return None
        return self.execute(job)

    def execute(self, job: Job) -> Job:
        self._emit("started", job, f"starting {job.kind}")
        try:
            self.store.heartbeat(job.id, progress=1, message=f"starting {job.kind}")
            if self.store.is_cancel_requested(job.id):
                self.store.mark_cancelled(job.id)
                return self._finish_event("cancelled", job, "cancelled before start")

            message = self._dispatch(job)

            if self.store.is_cancel_requested(job.id):
                self.store.mark_cancelled(job.id)
                return self._finish_event("cancelled", job, "cancelled before save")

            self.store.complete(job.id, message=message)
            return self._finish_event("done", job, message)
        except (
            ContentError,
            StaleContentError,
            EnglishGenerationError,
            HebrewTranslationError,
            QuizGenerationError,
            SummaryGenerationError,
            JobExecutionError,
            LLMError,
        ) as exc:
            detail = _error_detail(exc)
            self.store.fail(job.id, detail)
            return self._finish_event("failed", job, detail)
        except Exception as exc:  # unexpected bugs must not kill the worker
            detail = f"{type(exc).__name__}: {exc}"
            self.store.fail(job.id, detail)
            return self._finish_event("failed", job, detail)

    def _dispatch(self, job: Job) -> str:
        if job.kind == "english":
            return self._run_english(job)
        if job.kind == "hebrew":
            return self._run_hebrew(job)
        if job.kind == "summary":
            return self._run_summary(job)
        if job.kind == "quiz":
            return self._run_quiz(job)
        raise JobExecutionError(f"unknown job kind: {job.kind}")

    def _run_english(self, job: Job) -> str:
        """
        Run an English generation job.
        """
        if not job.episode_id:
            raise JobExecutionError("English jobs require an episode id")
        with episode_lock(self.config, job.episode_id, blocking=True):
            bundle, episode, episode_file = self._load_episode(job)
            if episode.review.english == "approved" and not _flag(job, "force"):
                raise JobExecutionError(
                    "English is approved; select 'Replace' to regenerate it"
                )
            episode_hash = file_content_hash(episode_file)
            line_hash = file_content_hash(bundle.line_path)

            targets = self._targets(episode)
            self._progress(job, 15, "generating English sentences")
            client = self._client()
            generation = generate_english(
                client=client,
                config=self.config,
                line=bundle.line,
                episode=episode,
                targets=targets,
                max_attempts=_attempts(job),
            )
            self._progress(job, 80, "saving English draft")

            updated_line, updated_episode = apply_english_generation(
                bundle.line,
                episode,
                generation,
                config=self.config,
                client=client,
            )
            save_episode(updated_episode, episode_file, expected_hash=episode_hash)
            if updated_line != bundle.line:
                save_line(updated_line, bundle.line_path, expected_hash=line_hash)
            return f"generated {len(generation.sentences)} English sentences"

    def _run_hebrew(self, job: Job) -> str:
        if not job.episode_id:
            raise JobExecutionError("Hebrew jobs require an episode id")
        with episode_lock(self.config, job.episode_id, blocking=True):
            bundle, episode, episode_file = self._load_episode(job)
            if episode.review.english != "approved":
                raise JobExecutionError(
                    "English must be approved before Hebrew translation"
                )
            episode_hash = file_content_hash(episode_file)
            line_hash = file_content_hash(bundle.line_path)

            targets = self._targets(episode)
            self._progress(job, 15, "translating Hebrew sentences")
            client = self._client()
            translation = translate_hebrew(
                client=client,
                config=self.config,
                line=bundle.line,
                episode=episode,
                targets=targets,
                stale_only=_flag(job, "stale_only"),
                max_attempts=_attempts(job),
            )
            if not translation.translated_keys:
                return "nothing to translate"

            self._progress(job, 80, "saving Hebrew draft")
            updated_line, updated_episode = apply_hebrew_translation(
                bundle.line,
                episode,
                translation,
                config=self.config,
                client=client,
            )
            save_episode(updated_episode, episode_file, expected_hash=episode_hash)
            if updated_line != bundle.line:
                save_line(updated_line, bundle.line_path, expected_hash=line_hash)
            return f"translated {len(translation.translated_keys)} sentences"

    def _run_summary(self, job: Job) -> str:
        with self._line_lock(job.line_id):
            bundle = self._load_line(job.line_id)
            if bundle.line.review.summary == "approved" and not _flag(job, "force"):
                raise JobExecutionError(
                    "Summary is already approved; select 'Replace an approved summary' to regenerate it"
                )

            locales = self._locales(job)
            line_hash = file_content_hash(bundle.line_path)
            client = self._client()
            updated = bundle.line
            for index, locale in enumerate(locales, start=1):
                self._progress(
                    job,
                    min(80, 10 + index * 60 // max(1, len(locales))),
                    f"generating {locale} summary",
                )
                generation = generate_summary(
                    client=client,
                    config=self.config,
                    line=updated,
                    episodes=bundle.episodes,
                    locale=locale,
                    max_attempts=_attempts(job),
                )
                updated = apply_summary_generation(
                    updated,
                    generation,
                    config=self.config,
                    client=client,
                )

            self._progress(job, 85, "saving summaries")
            save_line(updated, bundle.line_path, expected_hash=line_hash)
            return f"generated summaries: {', '.join(locales)}"

    def _run_quiz(self, job: Job) -> str:
        if not job.episode_id:
            raise JobExecutionError("Quiz jobs require an episode id")
        with episode_lock(self.config, job.episode_id, blocking=True):
            bundle, episode, episode_file = self._load_episode(job)
            locales = self._locales(job)
            episode_hash = file_content_hash(episode_file)
            for locale in locales:
                status = (
                    episode.review.quiz.he
                    if locale == "he"
                    else episode.review.quiz.en
                )
                if status == "approved" and not _flag(job, "force"):
                    raise JobExecutionError(
                        f"{locale} quiz is approved; select 'Replace' to regenerate it"
                    )

            targets = self._targets(episode, required=False)
            steps = job.payload.get("building_steps")
            if steps is None:
                steps = min(3, len(episode.sentences))
            if (
                not isinstance(steps, int)
                or not 0 <= steps <= MAX_BUILDING_STEPS
            ):
                raise JobExecutionError(
                    "building_steps must be an integer from 0 to "
                    f"{MAX_BUILDING_STEPS}"
                )

            client = self._client()
            updated = episode
            dropped = 0
            for index, locale in enumerate(locales, start=1):
                self._progress(
                    job,
                    min(80, 10 + index * 60 // max(1, len(locales))),
                    f"generating {locale} quiz",
                )
                generation = generate_quiz(
                    client=client,
                    config=self.config,
                    line=bundle.line,
                    episode=updated,
                    locale=locale,
                    targets=targets,
                    max_attempts=_attempts(job),
                )
                dropped += sum(
                    1
                    for warning in generation.report.warnings
                    if warning.code == "quiz_questions_dropped"
                )
                updated = apply_quiz_generation(
                    updated,
                    generation,
                    config=self.config,
                    client=client,
                    building_steps=steps,
                )

            self._progress(job, 85, "saving quizzes")
            save_episode(updated, episode_file, expected_hash=episode_hash)
            message = f"generated quizzes: {', '.join(locales)}"
            if dropped:
                message += " (dropped questions that failed validation)"
            return message

    def _load_line(self, line_id: str):
        line_dir = resolve_line_dir(self.config, line_id)
        if not line_dir.is_dir():
            raise JobExecutionError(f"quest line not found: {line_id}")
        return load_bundle(line_dir)

    def _load_episode(self, job: Job):
        bundle = self._load_line(job.line_id)
        if not job.episode_id or job.episode_id not in bundle.episodes:
            raise JobExecutionError(
                f"episode not found: {job.line_id}/{job.episode_id}"
            )
        return (
            bundle,
            bundle.episodes[job.episode_id],
            bundle.episode_path(job.episode_id),
        )

    def _targets(self, episode, *, required: bool = True):
        if not episode.targets:
            return []
        resolver = build_vocabulary_resolver(self.config)
        if resolver is None:
            if required:
                raise JobExecutionError(
                    "vocabulary database not found: "
                    f"{self.config.resolve(self.config.paths.db)}"
                )
            return []
        try:
            targets, report = resolve_targets(
                resolver,
                [target.sense_id for target in episode.targets],
            )
        finally:
            resolver.close()
        if report.errors:
            if required:
                raise JobExecutionError(
                    format_validation_report(report, subject="vocabulary")
                )
            return []
        return targets

    def _locales(self, job: Job) -> list[str]:
        requested = job.locale or "both"
        if requested == "both":
            return list(SUPPORTED_LOCALES)
        if requested not in SUPPORTED_LOCALES:
            raise JobExecutionError(f"unsupported locale: {requested}")
        return [requested]

    def _client(self) -> LLMClient:
        try:
            return self.client_factory(self.config)
        except LLMError as exc:
            raise JobExecutionError(str(exc)) from exc

    def _progress(self, job: Job, progress: int, message: str) -> None:
        self.store.heartbeat(job.id, progress=progress, message=message)

    def _line_lock(self, line_id: str):
        path = self.config.resolve(self.config.paths.locks) / f"{line_id}-line.lock"
        return file_lock(path, blocking=True)

    def _emit(self, event: str, job: Job, message: str) -> None:
        if self.on_event is not None:
            self.on_event(event, job, message)

    def _finish_event(self, event: str, job: Job, message: str) -> Job:
        refreshed = self.store.get(job.id) or job
        self._emit(event, refreshed, message)
        return refreshed


def _flag(job: Job, name: str) -> bool:
    return bool(job.payload.get(name, False))


def _attempts(job: Job) -> int | None:
    value = job.payload.get("max_attempts")
    if value is None:
        return None
    if not isinstance(value, int) or value < 1:
        raise JobExecutionError("max_attempts must be a positive integer")
    return value


def _error_detail(exc: BaseException) -> str:
    report = getattr(exc, "report", None)
    if report is not None:
        return format_validation_report(report, subject="job")
    return f"{type(exc).__name__}: {exc}"


__all__ = [
    "ClientFactory",
    "EventCallback",
    "JobExecutionError",
    "Worker",
]
