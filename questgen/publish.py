"""Assemble approved authoring content into the runtime quest JSON shape.

Publishing is the only step that writes under ``quests/``.  It runs every
review gate first, strips authoring-only fields, writes the runtime document
atomically, stores a snapshot of any previous version, and finally marks the
authoring line as published.

The runtime document must keep the shape the Flask app already understands:
``meta.generator == "quest_pipeline_v1"`` and one ``locales`` entry per
learning locale, each with an ordered ``episodes`` list.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from questgen.config import Config
from questgen.content import (
    LineBundle,
    file_content_hash,
    load_bundle,
    resolve_line_dir,
    save_line,
)
from questgen.schemas import Episode
from questgen.store import (
    StoreError,
    atomic_write_text,
    file_sha256,
    read_json,
    write_json,
)
from questgen.tasks.common import utc_timestamp
from questgen.tasks.english import validate_english_sentences
from questgen.tasks.hebrew import validate_hebrew_sentences
from questgen.tasks.quiz import validate_quiz
from questgen.validate import (
    ValidationIssue,
    ValidationReport,
    check_episode,
    format_validation_report,
    validate_line_bundle,
)
from questgen.vocabulary import build_vocabulary_resolver, resolve_targets

RUNTIME_SCHEMA_VERSION = "2.0.0"
RUNTIME_GENERATOR = "quest_pipeline_v1"
LOCALES = ("en", "he")
SNAPSHOT_DIR_NAME = "publish-snapshots"


class PublishError(RuntimeError):
    """Raised when a line cannot be published."""


@dataclass(frozen=True)
class PublishResult:
    quest_id: str
    path: Path
    snapshot_path: Path | None
    generated_at: str


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def quest_publish_path(config: Config, quest_id: str) -> Path:
    """Return ``quests/<quest-id>/<quest-id>.json`` for a quest line."""
    return config.resolve(config.paths.quests) / quest_id / f"{quest_id}.json"


def snapshot_directory(config: Config, quest_id: str) -> Path:
    return config.resolve(config.paths.runs) / SNAPSHOT_DIR_NAME / quest_id


def published_episode_order(path: Path) -> list[str] | None:
    """Read the published episode order, or ``None`` when nothing is published."""
    if not path.is_file():
        return None
    try:
        payload = read_json(path)
    except StoreError:
        return None
    try:
        episodes = payload["locales"]["en"]["episodes"]
    except (KeyError, TypeError):
        return None
    if not isinstance(episodes, list):
        return None
    order = [
        episode.get("episode_id")
        for episode in episodes
        if isinstance(episode, dict)
    ]
    if not all(isinstance(episode_id, str) for episode_id in order):
        return None
    return order


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _prefixed(issues: Sequence[ValidationIssue], prefix: str) -> list[ValidationIssue]:
    return [
        ValidationIssue(
            code=issue.code,
            message=issue.message,
            severity=issue.severity,
            path=f"{prefix}:{issue.path}" if issue.path else prefix,
        )
        for issue in issues
    ]


def _dedupe(report: ValidationReport) -> ValidationReport:
    seen: set[tuple[str, str, str | None]] = set()
    result = ValidationReport()
    for issue in report.issues:
        key = (issue.code, issue.message, issue.path)
        if key in seen:
            continue
        seen.add(key)
        result.add(issue)
    return result


def _episode_targets(
    config: Config,
    episode: Episode,
) -> tuple[list[Any], ValidationReport]:
    if not episode.targets:
        return [], ValidationReport()

    resolver = build_vocabulary_resolver(config)
    if resolver is None:
        report = ValidationReport()
        report.error(
            "vocabulary_unavailable",
            f"vocabulary database not found: {config.resolve(config.paths.db)}",
        )
        return [], report
    try:
        return resolve_targets(
            resolver,
            [target.sense_id for target in episode.targets],
            strict=True,
        )
    finally:
        resolver.close()


def _order_lock_issues(
    published_order: list[str] | None,
    current_order: Sequence[str],
) -> list[ValidationIssue]:
    if not published_order:
        return []
    if list(current_order[: len(published_order)]) != published_order:
        return [
            ValidationIssue(
                "episode_order_locked",
                "a published line may only append episodes; reordering or removing "
                "published episodes requires an explicit republish with reordering "
                "allowed",
                path="episode_order",
            )
        ]
    return []


def validate_publish(
    config: Config,
    bundle: LineBundle,
    *,
    allow_reorder: bool = False,
) -> ValidationReport:
    """Run every publish gate for a loaded line bundle."""
    report = validate_line_bundle(bundle)
    line = bundle.line

    if not line.episode_order:
        report.error("no_episodes", "a quest line must have at least one episode")

    if line.review.summary != "approved":
        report.error(
            "summary_not_approved",
            "the line summary must be approved before publishing",
            path="review.summary",
        )

    if not allow_reorder:
        report.extend(
            _order_lock_issues(
                published_episode_order(
                    quest_publish_path(config, line.quest_line_id)
                ),
                line.episode_order,
            )
        )

    for episode_id in line.episode_order:
        episode = bundle.episodes.get(episode_id)
        if episode is None:
            continue
        prefix = f"episodes/{episode_id}.json"
        check_episode(episode, line, report, prefix=prefix)

        for label, status in (
            ("English", episode.review.english),
            ("Hebrew", episode.review.hebrew),
            ("English quiz", episode.review.quiz.en),
            ("Hebrew quiz", episode.review.quiz.he),
        ):
            if status != "approved":
                report.error(
                    "not_approved",
                    f"{label} is {status!r}, not approved",
                    path=f"{prefix}:review",
                )

        targets, target_report = _episode_targets(config, episode)
        report.extend(_prefixed(target_report.issues, prefix))
        for target in targets:
            if target.state != "published":
                report.error(
                    "target_vocabulary_not_published",
                    f"target sense {target.sense_id} is {target.state}; "
                    "publish the vocabulary before publishing the quest",
                    path=f"{prefix}:targets[sense_id={target.sense_id}]",
                )
        if not target_report.errors:
            report.extend(
                _prefixed(
                    validate_english_sentences(
                        episode.sentences,
                        episode,
                        targets,
                        enforce_sentence_count=True,
                    ).issues,
                    prefix,
                )
            )
            report.extend(
                _prefixed(
                    validate_hebrew_sentences(
                        episode.sentences,
                        episode,
                        targets,
                        require_complete=True,
                    ).issues,
                    prefix,
                )
            )
        for locale in LOCALES:
            report.extend(
                _prefixed(validate_quiz(episode, locale).issues, prefix)
            )

    return _dedupe(report)


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


def _runtime_episode(
    episode: Episode, locale: str, *, allow_incomplete: bool = False
) -> dict[str, Any]:
    title = episode.title.en if locale == "en" else episode.title.he
    other_title = episode.title.he if locale == "en" else episode.title.en
    if not title and allow_incomplete:
        title = other_title
    sentences: list[dict[str, str]] = []
    for sentence in episode.sentences:
        variants = (
            sentence.variants.en if locale == "en" else sentence.variants.he
        )
        if variants is None:
            if not allow_incomplete:
                raise PublishError(
                    f"episode {episode.episode_id} sentence {sentence.key} has no "
                    f"{locale} variant"
                )
            variants = (
                sentence.variants.he if locale == "en" else sentence.variants.en
            )
        if variants is None:
            sentences.append(
                {
                    "id": sentence.key,
                    "male": "",
                    "female": "",
                }
            )
            continue
        sentences.append(
            {
                "id": sentence.key,
                "male": variants.male,
                "female": variants.female,
            }
        )

    quiz = episode.quizzes.en if locale == "en" else episode.quizzes.he
    runtime_episode = {
        "episode_id": episode.episode_id,
        "title": title,
        "story_sentences": sentences,
        "quiz": {
            "questions": [
                question.model_dump(mode="json", exclude_none=True)
                for question in quiz.questions
            ]
        },
        # Targets are resolved from canonical sense IDs at runtime.  The
        # surface-form list is a legacy field and stays empty for new content.
        "vocabulary_targets": [],
        "vocabulary_target_ids": [
            target.sense_id for target in episode.targets
        ],
    }
    if episode.pass_threshold is not None:
        runtime_episode["pass_threshold"] = episode.pass_threshold
    return runtime_episode


def build_runtime_quest(
    bundle: LineBundle,
    *,
    generated_at: str | None = None,
    allow_incomplete: bool = False,
) -> dict[str, Any]:
    """Assemble the runtime document from a loaded authoring bundle.

    ``allow_incomplete`` is intended for admin previews of drafts: missing
    locale variants fall back to the other locale instead of raising.
    Publishing always uses the strict default.
    """
    line = bundle.line
    locales: dict[str, Any] = {}
    for locale in LOCALES:
        text = line.locales.en if locale == "en" else line.locales.he
        other = line.locales.he if locale == "en" else line.locales.en
        title = text.title or (other.title if allow_incomplete else "")
        summary = text.summary or (other.summary if allow_incomplete else "")
        locales[locale] = {
            "locale": locale,
            "theme": line.theme,
            "title": title,
            "summary": summary,
            "episodes": [
                _runtime_episode(
                    bundle.episodes[episode_id],
                    locale,
                    allow_incomplete=allow_incomplete,
                )
                for episode_id in line.episode_order
            ],
        }

    return {
        "meta": {
            "schema_version": RUNTIME_SCHEMA_VERSION,
            "generator": RUNTIME_GENERATOR,
            "generated_at": generated_at or utc_timestamp(),
        },
        "quest_id": line.quest_line_id,
        "quest_line_id": line.quest_line_id,
        "unlock_cost": line.unlock_cost,
        "allowed_pet_type_ids": [line.pet_type_id],
        **(
            {"pass_threshold": line.pass_threshold}
            if line.pass_threshold is not None
            else {}
        ),
        "locales": locales,
    }


def _runtime_payload_errors(payload: dict[str, Any]) -> list[str]:
    """Validate against the Flask app's runtime schema when it is importable."""
    try:
        from quest_content import validate_quest_content
    except ImportError:  # pragma: no cover - only when used outside the app repo
        return []
    return list(validate_quest_content(payload))


# ---------------------------------------------------------------------------
# Publish
# ---------------------------------------------------------------------------


def _snapshot_path(config: Config, quest_id: str, path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    digest = file_sha256(path)[:12]
    return snapshot_directory(config, quest_id) / f"{stamp}-{digest}.json"


def _save_snapshot(config: Config, quest_id: str, path: Path) -> Path:
    snapshot = _snapshot_path(config, quest_id, path)
    atomic_write_text(snapshot, path.read_text(encoding="utf-8"))
    return snapshot


def publish_bundle(
    config: Config,
    bundle: LineBundle,
    *,
    generated_at: str | None = None,
    allow_reorder: bool = False,
) -> PublishResult:
    """Validate, assemble, and write a runtime quest for a loaded bundle."""
    report = validate_publish(config, bundle, allow_reorder=allow_reorder)
    if report.errors:
        raise PublishError(format_validation_report(report, subject="publish"))

    payload = build_runtime_quest(bundle, generated_at=generated_at)
    runtime_errors = _runtime_payload_errors(payload)
    if runtime_errors:
        raise PublishError(
            "assembled runtime quest failed validation:\n"
            + "\n".join(f"error: {message}" for message in runtime_errors)
        )

    quest_id = bundle.line.quest_line_id
    path = quest_publish_path(config, quest_id)
    snapshot_path = _save_snapshot(config, quest_id, path) if path.is_file() else None
    write_json(path, payload)

    updated_line = bundle.line.model_copy(deep=True)
    updated_line.review.publish = "published"
    try:
        save_line(
            updated_line,
            bundle.line_path,
            expected_hash=file_content_hash(bundle.line_path),
        )
    except StoreError as exc:
        raise PublishError(
            f"runtime content was written to {path}, but the authoring line "
            f"could not be marked published: {exc}. Re-run publish to retry."
        ) from exc

    return PublishResult(
        quest_id=quest_id,
        path=path,
        snapshot_path=snapshot_path,
        generated_at=payload["meta"]["generated_at"],
    )


def publish_line(
    config: Config,
    target: str | Path,
    *,
    generated_at: str | None = None,
    allow_reorder: bool = False,
) -> PublishResult:
    """Load a line by id or directory and publish it."""
    line_dir = resolve_line_dir(config, target)
    if not line_dir.is_dir():
        raise PublishError(f"quest line not found: {line_dir}")
    try:
        bundle = load_bundle(line_dir)
    except StoreError as exc:
        raise PublishError(str(exc)) from exc
    return publish_bundle(
        config,
        bundle,
        generated_at=generated_at,
        allow_reorder=allow_reorder,
    )


__all__ = [
    "LOCALES",
    "RUNTIME_GENERATOR",
    "RUNTIME_SCHEMA_VERSION",
    "PublishError",
    "PublishResult",
    "build_runtime_quest",
    "publish_bundle",
    "publish_line",
    "published_episode_order",
    "quest_publish_path",
    "snapshot_directory",
    "validate_publish",
]
