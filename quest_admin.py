"""Admin authoring and review surfaces for quest content.

The routes in this blueprint are the human side of the quest pipeline: they
edit the JSON authoring tree, enqueue generation jobs for the worker, and
validate content before approval or publishing.  Generation itself never runs
inside a request; every long-running action is queued in
``quest_generation_jobs`` and watched from the job status page.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from pydantic import ValidationError

from connections import SQLITE_DB_PATH, get_db_connection
from helpers import admin_required, login_required
from questgen.config import Config, load_config
from questgen.content import (
    ContentError,
    LineBundle,
    StaleContentError,
    episode_path,
    file_content_hash,
    load_bundle,
    quest_lines_root,
    save_episode,
    save_line,
)
from questgen.jobs import ActiveJobExists, Job, JobStore
from questgen.locks import LockError, episode_lock_path, file_lock
from questgen.publish import (
    PublishError,
    build_runtime_quest,
    publish_bundle,
    published_episode_order,
    quest_publish_path,
    validate_publish,
)
from questgen.schemas import (
    DASH_CASE_PATTERN,
    PET_NAME_TOKEN,
    Character,
    Episode,
    GenderedText,
    Line,
    Quiz,
    Sentence,
    Target,
)
from questgen.store import StoreError, read_json
from questgen.tasks.english import validate_english_sentences
from questgen.tasks.hebrew import validate_hebrew_sentences
from questgen.tasks.quiz import (
    MAX_BUILDING_STEPS,
    quiz_source_digest,
    validate_quiz,
)
from questgen.validate import (
    ValidationIssue,
    ValidationReport,
    check_episode,
    check_line,
    validate_line_bundle,
    validation_error_issues,
)
from questgen.vocabulary import (
    VocabularyTarget,
    build_vocabulary_resolver,
    resolve_targets,
)

ROOT = Path(__file__).resolve().parent
ID_RE = re.compile(DASH_CASE_PATTERN)
LOCALES = ("en", "he")
EPISODE_JOB_KINDS = ("english", "hebrew", "quiz")

_CONFIG_ENV_KEYS = (
    "QUESTGEN_CONTENT_DIR",
    "QUESTGEN_QUESTS_DIR",
    "QUESTGEN_PROMPTS_DIR",
    "QUESTGEN_LOCKS_DIR",
    "QUESTGEN_RUNS_DIR",
)

bp = Blueprint("quest_admin", __name__, url_prefix="/admin/quests")


class FormError(ValueError):
    """Raised when submitted form data cannot be used."""


# ---------------------------------------------------------------------------
# Configuration and path safety
# ---------------------------------------------------------------------------


def _config() -> Config:
    env = dict(os.environ)
    for key in _CONFIG_ENV_KEYS:
        value = current_app.config.get(key)
        if value:
            env[key] = str(value)
    db_override = current_app.config.get("QUESTGEN_DB_PATH")
    env["QUESTGEN_DB_PATH"] = str(db_override or SQLITE_DB_PATH)
    return load_config(root=ROOT, environ=env)


def _safe_line_dir(config: Config, line_id: str) -> Path:
    if not ID_RE.fullmatch(line_id or ""):
        abort(404)
    root = quest_lines_root(config).resolve()
    line_dir = (root / line_id).resolve()
    if line_dir.parent != root or not line_dir.is_dir():
        abort(404)
    return line_dir


def _safe_episode_id(episode_id: str) -> str:
    if not ID_RE.fullmatch(episode_id or ""):
        abort(404)
    return episode_id


def _load_bundle(config: Config, line_id: str) -> LineBundle:
    line_dir = _safe_line_dir(config, line_id)
    try:
        return load_bundle(line_dir)
    except StoreError as exc:
        abort(404, description=str(exc))


def _store(config: Config) -> JobStore:
    return JobStore(config.resolve(config.paths.db))


def _active_job(
    store: JobStore,
    line_id: str,
    episode_id: str | None = None,
) -> Job | None:
    return store.active_job(line_id=line_id, episode_id=episode_id)


def _pet_types() -> list[dict[str, Any]]:
    rows = get_db_connection().execute(
        "SELECT id, pet_type FROM pet_types ORDER BY pet_type"
    ).fetchall()
    return [{"id": int(row["id"]), "name": row["pet_type"]} for row in rows]


def _pet_type_names() -> dict[int, str]:
    return {row["id"]: row["name"] for row in _pet_types()}


# ---------------------------------------------------------------------------
# Vocabulary resolution
# ---------------------------------------------------------------------------


def _resolve_targets(
    config: Config,
    episode: Episode,
) -> tuple[list[VocabularyTarget], ValidationReport]:
    report = ValidationReport()
    if not episode.targets:
        return [], report
    resolver = build_vocabulary_resolver(config)
    if resolver is None:
        report.warning(
            "vocabulary_unavailable",
            f"vocabulary database not found: {config.resolve(config.paths.db)}",
        )
        return [], report
    try:
        return resolve_targets(resolver, [target.sense_id for target in episode.targets])
    finally:
        resolver.close()


def _target_map(
    config: Config,
    episode: Episode,
) -> tuple[dict[int, VocabularyTarget], ValidationReport]:
    targets, report = _resolve_targets(config, episode)
    return {target.sense_id: target for target in targets}, report


_EPISODE_ISSUE_PATH = re.compile(
    r"^episodes/(?P<episode_id>[^:.]+)\.json(?::(?P<field>.*))?$"
)
_SENSE_ISSUE_PATH = re.compile(r"sense_id=(?P<sense_id>\d+)")


def _sense_lemma_ids(sense_ids: set[int]) -> dict[int, int]:
    """Map sense ids to lemma ids so validation can link to the editor."""
    if not sense_ids:
        return {}
    placeholders = ", ".join("?" for _ in sense_ids)
    rows = get_db_connection().execute(
        f"SELECT id, lemma_id FROM sense WHERE id IN ({placeholders})",
        sorted(sense_ids),
    ).fetchall()
    return {int(row["id"]): int(row["lemma_id"]) for row in rows}


def _episode_issue_action(
    issue: ValidationIssue,
    vocab_links: dict[int, str],
) -> dict[str, str] | None:
    """Point an episode validation issue at the control that fixes it."""
    path = issue.path or ""
    match = _SENSE_ISSUE_PATH.search(path)
    if match is not None:
        url = vocab_links.get(int(match.group("sense_id")))
        if url is not None:
            return {"url": url, "label": "Edit vocabulary"}

    code = issue.code
    if code.startswith("hebrew_") or code == "missing_hebrew_variant":
        return {"url": "#hebrew", "label": "Review Hebrew"}
    if code.startswith("quiz_"):
        return {"url": "#quiz", "label": "Review quiz"}
    if code.startswith("target_vocabulary"):
        return None
    if code.startswith(
        ("english_", "target_", "sentence_", "too_few_sentences", "missing_")
    ):
        return {"url": "#english", "label": "Review English"}
    if code == "not_approved":
        if issue.message.startswith("Hebrew"):
            return {"url": "#hebrew", "label": "Review Hebrew"}
        if "quiz" in issue.message:
            return {"url": "#quiz", "label": "Review quiz"}
        if issue.message.startswith("English"):
            return {"url": "#english", "label": "Review English"}
    return None


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _prefixed(issues: list[ValidationIssue], prefix: str) -> list[ValidationIssue]:
    return [
        ValidationIssue(
            code=issue.code,
            message=issue.message,
            severity=issue.severity,
            path=f"{prefix}:{issue.path}" if issue.path else prefix,
        )
        for issue in issues
    ]


def _append_prefixed(
    report: ValidationReport,
    issues: list[ValidationIssue],
    prefix: str,
) -> None:
    report.extend(_prefixed(issues, prefix))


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


def _episode_prefix(episode_id: str) -> str:
    return f"episodes/{episode_id}.json"


def _approval_gate_report(
    config: Config,
    bundle: LineBundle,
    episode: Episode,
    locale: str,
) -> ValidationReport:
    """Mirror the approval route so the UI can disable the right button."""
    prefix = _episode_prefix(episode.episode_id)
    report = ValidationReport()
    check_episode(episode, bundle.line, report, prefix=prefix)
    targets, target_report = _resolve_targets(config, episode)
    report.extend(target_report.issues)
    if not target_report.errors:
        if locale == "en":
            _append_prefixed(
                report,
                validate_english_sentences(
                    episode.sentences,
                    episode,
                    targets,
                    enforce_sentence_count=True,
                ).issues,
                prefix,
            )
        else:
            _append_prefixed(
                report,
                validate_hebrew_sentences(
                    episode.sentences,
                    episode,
                    targets,
                    require_complete=True,
                ).issues,
                prefix,
            )
    return _dedupe(report)


def _display_report(
    config: Config,
    bundle: LineBundle,
    episode: Episode,
) -> ValidationReport:
    report = ValidationReport()
    prefix = _episode_prefix(episode.episode_id)
    check_episode(episode, bundle.line, report, prefix=prefix)
    targets, target_report = _resolve_targets(config, episode)
    report.extend(target_report.issues)
    _append_prefixed(
        report,
        validate_english_sentences(
            episode.sentences,
            episode,
            targets,
            enforce_sentence_count=True,
        ).issues,
        prefix,
    )
    _append_prefixed(
        report,
        validate_hebrew_sentences(episode.sentences, episode, targets).issues,
        prefix,
    )
    for locale in LOCALES:
        quiz = episode.quizzes.en if locale == "en" else episode.quizzes.he
        if quiz.questions:
            report.extend(validate_quiz(episode, locale).issues)
    return _dedupe(report)


# ---------------------------------------------------------------------------
# Form helpers
# ---------------------------------------------------------------------------


def _text(name: str, default: str = "") -> str:
    return (request.form.get(name) or default).strip()


def _integer(name: str, default: int | None = None) -> int:
    raw = (request.form.get(name) or "").strip()
    if raw == "" and default is not None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise FormError(f"{name} must be a whole number") from exc


def _optional_percent(name: str) -> float | None:
    raw = (request.form.get(name) or "").strip()
    if raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise FormError(f"{name} must be a percentage between 0 and 100") from exc
    if value < 0 or value > 100:
        raise FormError(f"{name} must be a percentage between 0 and 100")
    return round(value / 100.0, 4)


def _expected_hash() -> str | None:
    value = (request.form.get("expected_hash") or "").strip()
    return value or None


def _flash_validation(report: ValidationReport, subject: str) -> None:
    if not report.issues:
        flash(f"{subject}: OK")
        return
    for issue in report.errors[:6]:
        location = f" ({issue.path})" if issue.path else ""
        flash(f"{subject}: {issue.message}{location}")
    remaining = len(report.errors) - 6
    if remaining > 0:
        flash(f"{subject}: {remaining} more error(s)")


def _save_line_or_flash(
    line: Line,
    bundle: LineBundle,
    expected_hash: str | None,
) -> bool:
    try:
        save_line(line, bundle.line_path, expected_hash=expected_hash)
    except StaleContentError:
        flash("The line changed in another session. Reload before saving again.")
        return False
    except (ContentError, StoreError) as exc:
        flash(f"Could not save the line: {exc}")
        return False
    return True


def _save_episode_or_flash(
    episode: Episode,
    bundle: LineBundle,
    expected_hash: str | None,
) -> bool:
    path = bundle.episode_path(episode.episode_id)
    try:
        with file_lock(episode_lock_path(_config(), episode.episode_id), blocking=False):
            save_episode(episode, path, expected_hash=expected_hash)
    except LockError:
        flash("This episode is locked by a running generation job.")
        return False
    except StaleContentError:
        flash("The episode changed in another session. Reload before saving again.")
        return False
    except (ContentError, StoreError) as exc:
        flash(f"Could not save the episode: {exc}")
        return False
    return True


def _episode_or_404(bundle: LineBundle, episode_id: str) -> Episode:
    _safe_episode_id(episode_id)
    episode = bundle.episodes.get(episode_id)
    if episode is None:
        abort(404)
    return episode


def _updated_line(line: Line, **updates: Any) -> Line:
    data = line.model_dump(mode="json")
    data.update(updates)
    return Line.model_validate(data)


def _updated_episode(episode: Episode, **updates: Any) -> Episode:
    data = episode.model_dump(mode="json")
    data.update(updates)
    return Episode.model_validate(data)


def _next_sentence_key(sentences: list[Sentence]) -> str:
    highest = 0
    for sentence in sentences:
        highest = max(highest, int(sentence.key[1:]))
    return f"s{highest + 1}"


def _mark_english_changed(episode: Episode, *, changed: bool) -> None:
    if not changed:
        return
    if episode.review.english in ("approved", "reviewed"):
        episode.review.english = "reviewed"
    if episode.review.hebrew in ("generated", "reviewed", "approved"):
        episode.review.hebrew = "stale"
    for locale in LOCALES:
        quiz = episode.quizzes.en if locale == "en" else episode.quizzes.he
        status = episode.review.quiz.en if locale == "en" else episode.review.quiz.he
        if quiz.questions and status in ("generated", "reviewed", "approved"):
            if locale == "en":
                episode.review.quiz.en = "stale"
            else:
                episode.review.quiz.he = "stale"


def _mark_hebrew_changed(episode: Episode, *, changed: bool) -> None:
    if not changed:
        return
    if episode.review.hebrew in ("approved", "reviewed"):
        episode.review.hebrew = "reviewed"
    if episode.quizzes.he.questions and episode.review.quiz.he in (
        "generated",
        "reviewed",
        "approved",
    ):
        episode.review.quiz.he = "stale"


# ---------------------------------------------------------------------------
# Line list and editor
# ---------------------------------------------------------------------------


def _line_row(line_dir: Path, bundle: LineBundle) -> dict[str, Any]:
    line = bundle.line
    episodes = [bundle.episodes[episode_id] for episode_id in line.episode_order]
    return {
        "line_id": line.quest_line_id,
        "pet_type_id": line.pet_type_id,
        "title_en": line.locales.en.title or line.quest_line_id,
        "title_he": line.locales.he.title,
        "theme": line.theme,
        "level": line.level,
        "unlock_cost": line.unlock_cost,
        "summary_status": line.review.summary,
        "publish_status": line.review.publish,
        "episode_count": len(episodes),
        "english_approved": sum(
            1 for episode in episodes if episode.review.english == "approved"
        ),
        "hebrew_approved": sum(
            1 for episode in episodes if episode.review.hebrew == "approved"
        ),
        "quiz_approved": sum(
            1
            for episode in episodes
            if episode.review.quiz.en == "approved"
            and episode.review.quiz.he == "approved"
        ),
        "has_errors": not validate_line_bundle(bundle).ok,
        "line_dir": line_dir,
    }


def _line_rows(config: Config) -> tuple[list[dict[str, Any]], list[str]]:
    root = quest_lines_root(config)
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    if not root.is_dir():
        return rows, errors
    for line_dir in sorted(root.iterdir()):
        if not line_dir.is_dir() or line_dir.name.startswith("."):
            continue
        try:
            bundle = load_bundle(line_dir)
        except StoreError as exc:
            errors.append(f"{line_dir.name}: {exc}")
            continue
        rows.append(_line_row(line_dir, bundle))
    return rows, errors


@bp.get("/")
@login_required
@admin_required
def index():
    config = _config()
    rows, errors = _line_rows(config)
    names = _pet_type_names()
    groups: dict[int, dict[str, Any]] = {}
    for row in rows:
        group = groups.setdefault(
            row["pet_type_id"],
            {
                "pet_type_id": row["pet_type_id"],
                "animal": names.get(row["pet_type_id"], "Unknown animal"),
                "lines": [],
            },
        )
        group["lines"].append(row)
    ordered_groups = sorted(groups.values(), key=lambda group: group["animal"].casefold())
    return render_template(
        "admin/quests.html",
        groups=ordered_groups,
        errors=errors,
        pet_types=_pet_types(),
        content_root=quest_lines_root(config),
    )


@bp.get("/<line_id>/")
@login_required
@admin_required
def line_editor(line_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    store = _store(config)
    active_summary = _active_job(store, line_id)
    episode_rows = []
    summary_readiness = {}
    for locale, field in (("en", "english"), ("he", "hebrew")):
        blocked = [
            episode_id
            for episode_id in bundle.line.episode_order
            if getattr(bundle.episodes[episode_id].review, field) != "approved"
        ]
        summary_readiness[locale] = {"ready": not blocked, "blocked": blocked}
    for episode_id in bundle.line.episode_order:
        episode = bundle.episodes[episode_id]
        report = _display_report(config, bundle, episode)
        episode_rows.append(
            {
                "episode": episode,
                "errors": len(report.errors),
                "warnings": len(report.warnings),
                "active_job": _active_job(store, line_id, episode_id),
            }
        )
    return render_template(
        "admin/quest_line.html",
        line=bundle.line,
        episodes=episode_rows,
        summary_readiness=summary_readiness,
        pet_types=_pet_types(),
        expected_hash=file_content_hash(bundle.line_path),
        summary_job=active_summary,
        jobs=store.list_jobs(line_id=line_id, limit=8),
    )


@bp.post("/<line_id>/")
@login_required
@admin_required
def save_line_metadata(line_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    try:
        pet_type_id = _integer("pet_type_id", bundle.line.pet_type_id)
        unlock_cost = _integer("unlock_cost", bundle.line.unlock_cost)
        pass_threshold = _optional_percent("pass_threshold")
    except FormError as exc:
        flash(str(exc))
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))

    locales = {
        "en": {
            "title": _text("title_en"),
            "summary": _text("summary_en"),
        },
        "he": {
            "title": _text("title_he"),
            "summary": _text("summary_he"),
        },
    }
    try:
        candidate = _updated_line(
            bundle.line,
            pet_type_id=pet_type_id,
            theme=_text("theme"),
            level=_text("level") or "A2",
            unlock_cost=unlock_cost,
            pass_threshold=pass_threshold,
            locales=locales,
        )
    except ValidationError as exc:
        report = ValidationReport()
        report.extend(validation_error_issues(exc))
        _flash_validation(report, "Line")
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))

    old_texts = {
        "en": bundle.line.locales.en.summary,
        "he": bundle.line.locales.he.summary,
    }
    new_texts = {
        "en": candidate.locales.en.summary,
        "he": candidate.locales.he.summary,
    }
    if old_texts != new_texts:
        if candidate.review.summary in ("approved", "generated"):
            candidate.review.summary = "stale"
        if not new_texts["en"].strip() and not new_texts["he"].strip():
            candidate.review.summary = "missing"
        elif candidate.review.summary == "missing":
            candidate.review.summary = "generated"

    if _save_line_or_flash(candidate, bundle, _expected_hash()):
        flash("Saved the quest line.")
    return redirect(url_for("quest_admin.line_editor", line_id=line_id))


@bp.post("/<line_id>/summary/approve")
@login_required
@admin_required
def approve_line_summary(line_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    candidate = _updated_line(bundle.line)
    candidate.review.summary = "approved"
    report = ValidationReport()
    check_line(candidate, report)
    if report.errors:
        _flash_validation(report, "Summary")
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))
    if _save_line_or_flash(candidate, bundle, _expected_hash()):
        flash("Approved the line summary.")
    return redirect(url_for("quest_admin.line_editor", line_id=line_id))


@bp.post("/<line_id>/summary/generate")
@login_required
@admin_required
def generate_line_summary(line_id: str):
    config = _config()
    _load_bundle(config, line_id)
    store = _store(config)
    locale = _text("locale") or "both"
    try:
        job = store.enqueue(
            kind="summary",
            line_id=line_id,
            locale=locale,
            payload={
                "force": bool(request.form.get("force")),
                "max_attempts": _optional_attempts(),
            },
        )
    except ActiveJobExists:
        flash("A generation job is already active for this quest line.")
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))
    flash(f"Queued summary job #{job.id}.")
    return redirect(url_for("quest_admin.job_status", job_id=job.id))


@bp.post("/<line_id>/episodes")
@login_required
@admin_required
def add_episode(line_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode_id = _text("episode_id")
    if not ID_RE.fullmatch(episode_id):
        flash("Episode id must be dash-case, for example garden-adventure-ep03.")
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))
    if episode_id in bundle.episodes:
        flash(f"Episode {episode_id} already exists.")
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))

    episode = Episode(
        episode_id=episode_id,
        title={"en": _text("title_en"), "he": _text("title_he")},
        storyline_en=_text("storyline_en"),
        characters=[Character(name=PET_NAME_TOKEN, role="pet")],
    )
    new_path = episode_path(bundle.line_dir, episode_id)
    candidate = _updated_line(
        bundle.line,
        episode_order=[*bundle.line.episode_order, episode_id],
    )
    try:
        save_episode(episode, new_path)
        save_line(candidate, bundle.line_path, expected_hash=_expected_hash())
    except (StaleContentError, ContentError, StoreError) as exc:
        new_path.unlink(missing_ok=True)
        flash(f"Could not add the episode: {exc}")
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))
    flash(f"Added episode {episode_id}.")
    return redirect(
        url_for(
            "quest_admin.episode_editor",
            line_id=line_id,
            episode_id=episode_id,
        )
    )


@bp.post("/<line_id>/episodes/<episode_id>/move")
@login_required
@admin_required
def move_episode(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    _episode_or_404(bundle, episode_id)
    direction = _text("direction")
    order = list(bundle.line.episode_order)
    index = order.index(episode_id)
    if direction == "up" and index > 0:
        order[index - 1], order[index] = order[index], order[index - 1]
    elif direction == "down" and index < len(order) - 1:
        order[index + 1], order[index] = order[index], order[index + 1]
    else:
        return redirect(url_for("quest_admin.line_editor", line_id=line_id))
    candidate = _updated_line(bundle.line, episode_order=order)
    if _save_line_or_flash(candidate, bundle, _expected_hash()):
        flash("Updated the episode order.")
    return redirect(url_for("quest_admin.line_editor", line_id=line_id))


# ---------------------------------------------------------------------------
# Episode editor
# ---------------------------------------------------------------------------


def _job_payload() -> dict[str, Any]:
    payload: dict[str, Any] = {"force": bool(request.form.get("force"))}
    attempts = _optional_attempts()
    if attempts is not None:
        payload["max_attempts"] = attempts
    if request.form.get("stale_only"):
        payload["stale_only"] = True
    return payload


def _optional_attempts() -> int | None:
    raw = (request.form.get("max_attempts") or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise FormError("max_attempts must be a whole number") from exc
    if value < 1:
        raise FormError("max_attempts must be at least 1")
    return value


@bp.get("/<line_id>/episodes/<episode_id>/")
@login_required
@admin_required
def episode_editor(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    store = _store(config)
    active = _active_job(store, line_id, episode_id)
    report = _display_report(config, bundle, episode)
    english_gate = _approval_gate_report(config, bundle, episode, "en")
    hebrew_gate = _approval_gate_report(config, bundle, episode, "he")
    target_map, target_report = _target_map(config, episode)
    target_sense_ids = {target.sense_id for target in episode.targets}
    lemma_by_sense = _sense_lemma_ids(target_sense_ids)
    vocab_links = {
        sense_id: url_for("admin_vocabulary_edit", lemma_id=lemma_id)
        for sense_id, lemma_id in lemma_by_sense.items()
    }
    issue_rows = [
        (issue, _episode_issue_action(issue, vocab_links))
        for issue in report.issues
    ]
    target_issue_rows = [
        (issue, _episode_issue_action(issue, vocab_links))
        for issue in target_report.issues
    ]
    quiz_json = {
        locale: json.dumps(
            (
                episode.quizzes.en if locale == "en" else episode.quizzes.he
            ).model_dump(mode="json", exclude_none=True),
            ensure_ascii=False,
            indent=2,
        )
        for locale in LOCALES
    }
    return render_template(
        "admin/quest_episode.html",
        line=bundle.line,
        episode=episode,
        report=report,
        target_map=target_map,
        target_report=target_report,
        vocab_links=vocab_links,
        issue_rows=issue_rows,
        target_issue_rows=target_issue_rows,
        english_blocked=bool(english_gate.errors),
        hebrew_blocked=bool(hebrew_gate.errors),
        quiz_json=quiz_json,
        active_job=active,
        locked=active is not None,
        expected_hash=file_content_hash(bundle.episode_path(episode_id)),
        jobs=store.list_jobs(line_id=line_id, episode_id=episode_id, limit=8),
        tab=request.args.get("tab", "storyline"),
    )


@bp.post("/<line_id>/episodes/<episode_id>/storyline")
@login_required
@admin_required
def save_storyline(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    if _active_job(_store(config), line_id, episode_id):
        flash("This episode is locked by a running generation job.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    try:
        characters = _characters_from_form()
        targets = _targets_from_form()
        pass_threshold = _optional_percent("pass_threshold")
        candidate = _updated_episode(
            episode,
            title={"en": _text("title_en"), "he": _text("title_he")},
            storyline_en=_text("storyline_en"),
            pass_threshold=pass_threshold,
            characters=[character.model_dump(mode="json") for character in characters],
            targets=[target.model_dump(mode="json") for target in targets],
        )
    except (FormError, ValidationError) as exc:
        if isinstance(exc, ValidationError):
            report = ValidationReport()
            report.extend(validation_error_issues(exc))
            _flash_validation(report, "Episode")
        else:
            flash(str(exc))
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    changed = (
        episode.storyline_en != candidate.storyline_en
        or episode.characters != candidate.characters
        or episode.targets != candidate.targets
    )
    _mark_english_changed(candidate, changed=changed)
    if _save_episode_or_flash(candidate, bundle, _expected_hash()):
        flash("Saved the episode storyline.")
    return redirect(
        url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
    )


def _characters_from_form() -> list[Character]:
    names = request.form.getlist("character_name")
    roles = request.form.getlist("character_role")
    genders = request.form.getlist("character_gender")
    characters: list[Character] = []
    for index, name in enumerate(names):
        name = (name or "").strip()
        if not name:
            continue
        role = roles[index] if index < len(roles) else "supporting"
        gender = genders[index] if index < len(genders) else ""
        if role not in ("pet", "supporting"):
            raise FormError(f"invalid role for character {name}")
        character = Character(name=name, role=role, gender=gender or None)
        characters.append(character)
    if not characters:
        raise FormError("an episode needs at least one character")
    return characters


def _targets_from_form() -> list[Target]:
    sense_ids = request.form.getlist("target_sense_id")
    sentence_keys = request.form.getlist("target_sentence_key")
    targets: list[Target] = []
    seen: set[int] = set()
    for index, raw in enumerate(sense_ids):
        raw = (raw or "").strip()
        if not raw:
            continue
        try:
            sense_id = int(raw)
        except ValueError as exc:
            raise FormError(f"target sense id must be a number: {raw}") from exc
        if sense_id <= 0:
            raise FormError("target sense id must be positive")
        if sense_id in seen:
            continue
        seen.add(sense_id)
        sentence_key = (
            sentence_keys[index].strip()
            if index < len(sentence_keys) and sentence_keys[index].strip()
            else None
        )
        targets.append(Target(sense_id=sense_id, sentence_key=sentence_key))
    return targets


@bp.post("/<line_id>/episodes/<episode_id>/english")
@login_required
@admin_required
def save_english(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    if _active_job(_store(config), line_id, episode_id):
        flash("This episode is locked by a running generation job.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    action = _text("action") or "save"
    verb, _, action_key = action.partition(":")
    try:
        if action == "add":
            candidate = _updated_episode(
                episode,
                sentences=[
                    *[sentence.model_dump(mode="json") for sentence in episode.sentences],
                    Sentence(
                        key=_next_sentence_key(list(episode.sentences)),
                        variants={"en": GenderedText()},
                    ).model_dump(mode="json"),
                ],
            )
        elif verb == "delete":
            key = action_key
            sentences = [s for s in episode.sentences if s.key != key]
            if len(sentences) == len(episode.sentences):
                raise FormError("unknown sentence key")
            targets = [
                target.model_copy(update={"sentence_key": None})
                if target.sentence_key == key
                else target
                for target in episode.targets
            ]
            candidate = _updated_episode(
                episode,
                sentences=[sentence.model_dump(mode="json") for sentence in sentences],
                targets=[target.model_dump(mode="json") for target in targets],
            )
        elif verb in ("move_up", "move_down"):
            key = action_key
            sentences = list(episode.sentences)
            index = next((i for i, s in enumerate(sentences) if s.key == key), None)
            if index is None:
                raise FormError("unknown sentence key")
            swap = index - 1 if verb == "move_up" else index + 1
            if swap < 0 or swap >= len(sentences):
                return redirect(
                    url_for(
                        "quest_admin.episode_editor",
                        line_id=line_id,
                        episode_id=episode_id,
                    )
                )
            sentences[index], sentences[swap] = sentences[swap], sentences[index]
            candidate = _updated_episode(
                episode,
                sentences=[sentence.model_dump(mode="json") for sentence in sentences],
            )
        elif action == "save":
            candidate = _updated_episode(
                episode,
                sentences=_edited_english_sentences(episode),
            )
        else:
            raise FormError(f"unknown action: {action}")
    except (FormError, ValidationError) as exc:
        flash(str(exc))
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    old_by_key = {sentence.key: sentence for sentence in episode.sentences}
    changed = any(
        old_by_key.get(sentence.key) is None
        or old_by_key[sentence.key].variants.en != sentence.variants.en
        for sentence in candidate.sentences
    ) or len(candidate.sentences) != len(episode.sentences)
    if changed:
        for sentence in candidate.sentences:
            old = old_by_key.get(sentence.key)
            if old is not None and old.variants.he is not None and old.variants.en != sentence.variants.en:
                sentence.hebrew_stale = True
    _mark_english_changed(candidate, changed=changed)
    if _save_episode_or_flash(candidate, bundle, _expected_hash()):
        flash("Saved the English sentences.")
    return redirect(
        url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
    )


def _edited_english_sentences(episode: Episode) -> list[dict[str, Any]]:
    keys = request.form.getlist("row_key")
    if not keys:
        raise FormError("the English editor submitted no rows")
    if sorted(keys) != sorted(sentence.key for sentence in episode.sentences):
        raise FormError("the sentence rows do not match the episode")
    by_key = {sentence.key: sentence for sentence in episode.sentences}
    rows: list[dict[str, Any]] = []
    for key in keys:
        old = by_key[key]
        english = GenderedText(
            male=_text(f"en_male_{key}"),
            female=_text(f"en_female_{key}"),
        )
        row = old.model_copy(update={"variants": old.variants.model_copy(update={"en": english})})
        rows.append(row.model_dump(mode="json"))
    return rows


@bp.post("/<line_id>/episodes/<episode_id>/english/approve")
@login_required
@admin_required
def approve_english(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    candidate = _updated_episode(episode)
    candidate.review.english = "approved"

    report = ValidationReport()
    check_episode(
        candidate,
        bundle.line,
        report,
        prefix=_episode_prefix(episode_id),
    )
    targets, target_report = _resolve_targets(config, candidate)
    report.extend(target_report.issues)
    if not target_report.errors:
        _append_prefixed(
            report,
            validate_english_sentences(
                candidate.sentences,
                candidate,
                targets,
                enforce_sentence_count=True,
            ).issues,
            _episode_prefix(episode_id),
        )
    if report.errors:
        _flash_validation(report, "English approval")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    if _save_episode_or_flash(candidate, bundle, _expected_hash()):
        flash("Approved the English story.")
    return redirect(
        url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
    )


@bp.post("/<line_id>/episodes/<episode_id>/hebrew")
@login_required
@admin_required
def save_hebrew(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    if _active_job(_store(config), line_id, episode_id):
        flash("This episode is locked by a running generation job.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    keys = request.form.getlist("row_key")
    if not keys or sorted(keys) != sorted(sentence.key for sentence in episode.sentences):
        flash("The Hebrew rows do not match the English sentence order.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    by_key = {sentence.key: sentence for sentence in episode.sentences}
    rows: list[dict[str, Any]] = []
    changed = False
    for key in keys:
        old = by_key[key]
        male = _text(f"he_male_{key}")
        female = _text(f"he_female_{key}")
        variants = old.variants.model_copy(
            update={
                "he": GenderedText(male=male, female=female)
                if (male or female)
                else None
            }
        )
        row = old.model_copy(update={"variants": variants, "hebrew_stale": False})
        if row.variants.he != old.variants.he:
            changed = True
        rows.append(row.model_dump(mode="json"))
    candidate = _updated_episode(episode, sentences=rows)
    _mark_hebrew_changed(candidate, changed=changed)
    if _save_episode_or_flash(candidate, bundle, _expected_hash()):
        flash("Saved the Hebrew sentences.")
    return redirect(
        url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
    )


@bp.post("/<line_id>/episodes/<episode_id>/hebrew/approve")
@login_required
@admin_required
def approve_hebrew(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    candidate = _updated_episode(episode)
    candidate.review.hebrew = "approved"

    report = ValidationReport()
    check_episode(
        candidate,
        bundle.line,
        report,
        prefix=_episode_prefix(episode_id),
    )
    targets, target_report = _resolve_targets(config, candidate)
    report.extend(target_report.issues)
    if not target_report.errors:
        _append_prefixed(
            report,
            validate_hebrew_sentences(
                candidate.sentences,
                candidate,
                targets,
                require_complete=True,
            ).issues,
            _episode_prefix(episode_id),
        )
    if report.errors:
        _flash_validation(report, "Hebrew approval")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    if _save_episode_or_flash(candidate, bundle, _expected_hash()):
        flash("Approved the Hebrew story.")
    return redirect(
        url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
    )


@bp.post("/<line_id>/episodes/<episode_id>/quiz")
@login_required
@admin_required
def save_quiz(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    locale = _text("locale")
    if locale not in LOCALES:
        flash("Choose a learning locale.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    raw = request.form.get("quiz_json") or "{}"
    try:
        payload = json.loads(raw)
        quiz = Quiz.model_validate(payload)
    except json.JSONDecodeError as exc:
        flash(f"Quiz JSON is not valid: {exc}")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    except ValidationError as exc:
        report = ValidationReport()
        report.extend(validation_error_issues(exc))
        _flash_validation(report, "Quiz")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    quizzes = episode.quizzes.model_copy(update={locale: quiz})
    candidate = _updated_episode(episode, quizzes=quizzes.model_dump(mode="json"))
    if quiz.questions:
        if locale == "en":
            candidate.review.quiz.en = "reviewed"
        else:
            candidate.review.quiz.he = "reviewed"
    else:
        if locale == "en":
            candidate.review.quiz.en = "missing"
        else:
            candidate.review.quiz.he = "missing"
    if candidate.quiz_generation is not None:
        metadata = (
            candidate.quiz_generation.en
            if locale == "en"
            else candidate.quiz_generation.he
        )
        if metadata is not None:
            metadata.source_digest = quiz_source_digest(candidate, locale)
    if _save_episode_or_flash(candidate, bundle, _expected_hash()):
        flash(f"Saved the {locale} quiz. Validate and approve it when ready.")
    return redirect(
        url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
    )


@bp.post("/<line_id>/episodes/<episode_id>/quiz/approve")
@login_required
@admin_required
def approve_quiz(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    episode = _episode_or_404(bundle, episode_id)
    locale = _text("locale")
    if locale not in LOCALES:
        flash("Choose a learning locale.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    candidate = _updated_episode(episode)
    if locale == "en":
        candidate.review.quiz.en = "approved"
    else:
        candidate.review.quiz.he = "approved"

    report = ValidationReport()
    check_episode(
        candidate,
        bundle.line,
        report,
        prefix=_episode_prefix(episode_id),
    )
    report.extend(validate_quiz(candidate, locale).issues)
    if report.errors:
        _flash_validation(report, f"{locale} quiz approval")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    if _save_episode_or_flash(candidate, bundle, _expected_hash()):
        flash(f"Approved the {locale} quiz.")
    return redirect(
        url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
    )


@bp.post("/<line_id>/episodes/<episode_id>/generate")
@login_required
@admin_required
def generate_episode(line_id: str, episode_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    _episode_or_404(bundle, episode_id)
    kind = _text("kind")
    if kind not in EPISODE_JOB_KINDS:
        flash("Choose a valid generation kind.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    locale = _text("locale") or ("both" if kind == "quiz" else None)
    if kind == "quiz" and locale not in (*LOCALES, "both"):
        flash("Choose a valid quiz locale.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    try:
        payload = _job_payload()
        if kind == "quiz":
            raw_steps = (request.form.get("building_steps") or "").strip()
            if raw_steps:
                try:
                    steps = int(raw_steps)
                except ValueError as exc:
                    raise FormError("building_steps must be a whole number") from exc
                if not 0 <= steps <= MAX_BUILDING_STEPS:
                    raise FormError(
                        f"building_steps must be between 0 and {MAX_BUILDING_STEPS}"
                    )
                payload["building_steps"] = steps
    except FormError as exc:
        flash(str(exc))
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )

    store = _store(config)
    try:
        job = store.enqueue(
            kind=kind,
            line_id=line_id,
            episode_id=episode_id,
            locale=locale,
            payload=payload,
        )
    except ActiveJobExists:
        flash("A generation job is already active for this episode.")
        return redirect(
            url_for("quest_admin.episode_editor", line_id=line_id, episode_id=episode_id)
        )
    flash(f"Queued {kind} job #{job.id}.")
    return redirect(url_for("quest_admin.job_status", job_id=job.id))


# ---------------------------------------------------------------------------
# Job status
# ---------------------------------------------------------------------------


def _job_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "kind": job.kind,
        "line_id": job.line_id,
        "episode_id": job.episode_id,
        "locale": job.locale,
        "state": job.state,
        "progress": job.progress,
        "message": job.message,
        "error": job.error,
        "attempts": job.attempts,
        "cancel_requested": job.cancel_requested,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


@bp.get("/jobs/")
@login_required
@admin_required
def jobs():
    config = _config()
    store = _store(config)
    return render_template(
        "admin/quest_jobs.html",
        jobs=store.list_jobs(limit=50),
    )


@bp.get("/jobs/<int:job_id>/")
@login_required
@admin_required
def job_status(job_id: int):
    config = _config()
    store = _store(config)
    job = store.get(job_id)
    if job is None:
        abort(404)
    return render_template(
        "admin/quest_job.html",
        job=job,
        jobs=store.list_jobs(
            line_id=job.line_id,
            episode_id=job.episode_id,
            limit=20,
        ),
    )


@bp.get("/jobs.json")
@login_required
@admin_required
def jobs_json():
    config = _config()
    store = _store(config)
    raw_ids = (request.args.get("ids") or "").strip()
    if raw_ids:
        jobs_by_id = []
        for raw in raw_ids.split(","):
            try:
                job = store.get(int(raw))
            except ValueError:
                continue
            if job is not None:
                jobs_by_id.append(job)
        return jsonify({"jobs": [_job_dict(job) for job in jobs_by_id]})
    return jsonify(
        {"jobs": [_job_dict(job) for job in store.list_jobs(limit=50)]}
    )


@bp.get("/jobs/<int:job_id>.json")
@login_required
@admin_required
def job_json(job_id: int):
    config = _config()
    store = _store(config)
    job = store.get(job_id)
    if job is None:
        abort(404)
    return jsonify({"job": _job_dict(job)})


@bp.post("/jobs/<int:job_id>/cancel")
@login_required
@admin_required
def cancel_job(job_id: int):
    config = _config()
    store = _store(config)
    job = store.get(job_id)
    if job is None:
        abort(404)
    updated = store.cancel(job_id)
    if updated is None:
        abort(404)
    flash(f"Job #{job_id} is {updated.state}.")
    return redirect(url_for("quest_admin.job_status", job_id=job_id))


# ---------------------------------------------------------------------------
# Publish screen and vocabulary queue
# ---------------------------------------------------------------------------


def _publish_issue_groups(
    line_id: str,
    bundle: LineBundle,
    report,
) -> list[dict[str, Any]]:
    """Attach an actionable link to each publish issue, grouped by episode."""
    sense_ids = {
        int(match.group("sense_id"))
        for issue in report.issues
        if (match := _SENSE_ISSUE_PATH.search(issue.path or ""))
    }
    lemma_by_sense = _sense_lemma_ids(sense_ids)

    groups: dict[str, dict[str, Any]] = {}
    for episode_id in bundle.line.episode_order:
        episode = bundle.episodes[episode_id]
        groups[episode_id] = {
            "episode_id": episode_id,
            "title": episode.title.en or episode_id,
            "url": url_for(
                "quest_admin.episode_editor",
                line_id=line_id,
                episode_id=episode_id,
            ),
            "issues": [],
        }
    groups[""] = {
        "episode_id": None,
        "title": "Line",
        "url": url_for("quest_admin.line_editor", line_id=line_id),
        "issues": [],
    }

    for issue in report.issues:
        path = issue.path or ""
        episode_id = ""
        match = _EPISODE_ISSUE_PATH.match(path)
        if match and match.group("episode_id") in bundle.episodes:
            episode_id = match.group("episode_id")

        action_url = None
        action_label = None

        sense_match = _SENSE_ISSUE_PATH.search(path)
        if sense_match:
            lemma_id = lemma_by_sense.get(int(sense_match.group("sense_id")))
            if lemma_id is not None:
                action_url = url_for("admin_vocabulary_edit", lemma_id=lemma_id)
                action_label = "Edit vocabulary"

        if action_url is None and episode_id:
            anchor = ""
            if issue.code == "quiz_type_missing":
                anchor = "#quiz"
            elif issue.code == "not_approved":
                if issue.message.startswith("Hebrew"):
                    anchor = "#hebrew"
                elif "quiz" in issue.message:
                    anchor = "#quiz"
                elif issue.message.startswith("English"):
                    anchor = "#english"
            action_url = groups[episode_id]["url"] + anchor
            action_label = "Open episode"

        groups[episode_id]["issues"].append(
            {
                "severity": issue.severity,
                "code": issue.code,
                "message": issue.message,
                "path": issue.path,
                "action_url": action_url,
                "action_label": action_label,
            }
        )

    return [group for group in groups.values() if group["issues"]]


@bp.get("/<line_id>/publish/")
@login_required
@admin_required
def publish_screen(line_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    allow_reorder = request.args.get("allow_reorder") == "1"
    report = validate_publish(config, bundle, allow_reorder=allow_reorder)
    preview_path = quest_publish_path(config, bundle.line.quest_line_id)
    preview = None
    preview_error = None
    draft_runtime = None
    draft_preview_error = None
    try:
        draft_runtime = build_runtime_quest(bundle, allow_incomplete=True)
    except (PublishError, KeyError, TypeError, ValueError) as exc:
        draft_preview_error = str(exc)
    if not report.errors:
        if draft_preview_error:
            preview_error = draft_preview_error
        else:
            preview = draft_runtime
    elif preview_path.is_file():
        try:
            preview = read_json(preview_path)
        except StoreError as exc:
            preview_error = str(exc)
    elif draft_preview_error:
        preview_error = draft_preview_error

    summary = {
        "episodes": len(bundle.line.episode_order),
        "english_approved": sum(
            1
            for episode in bundle.episodes.values()
            if episode.review.english == "approved"
        ),
        "hebrew_approved": sum(
            1
            for episode in bundle.episodes.values()
            if episode.review.hebrew == "approved"
        ),
        "quizzes_approved": sum(
            1
            for episode in bundle.episodes.values()
            if episode.review.quiz.en == "approved"
            and episode.review.quiz.he == "approved"
        ),
    }
    return render_template(
        "admin/quest_publish.html",
        line=bundle.line,
        report=report,
        issue_groups=_publish_issue_groups(line_id, bundle, report),
        summary=summary,
        preview=preview,
        preview_error=preview_error,
        preview_ready=bool(draft_runtime),
        preview_path=preview_path,
        published_order=published_episode_order(preview_path),
        allow_reorder=allow_reorder,
    )


@bp.post("/<line_id>/publish/")
@login_required
@admin_required
def publish_line_action(line_id: str):
    config = _config()
    bundle = _load_bundle(config, line_id)
    allow_reorder = bool(request.form.get("allow_reorder"))
    try:
        result = publish_bundle(
            config,
            bundle,
            allow_reorder=allow_reorder,
        )
    except PublishError as exc:
        for message in str(exc).splitlines():
            flash(message)
        return redirect(url_for("quest_admin.publish_screen", line_id=line_id))
    flash(f"Published {result.quest_id} to {result.path}.")
    if result.snapshot_path is not None:
        flash(f"Snapshot saved to {result.snapshot_path}.")
    return redirect(url_for("quest_admin.publish_screen", line_id=line_id))


@bp.get("/vocabulary/")
@login_required
@admin_required
def vocabulary_queue():
    db = get_db_connection()
    rows = db.execute(
        """
        SELECT
            l.id AS lemma_id,
            l.state AS state,
            lf.value AS form,
            lang.charcode AS charcode
        FROM lemma AS l
        LEFT JOIN lemma_form AS lf
            ON lf.lemma_id = l.id AND lf.is_primary = 1
        LEFT JOIN languages AS lang ON lang.id = l.language_id
        WHERE l.state IN ('draft', 'review')
        ORDER BY l.id
        LIMIT 200
        """
    ).fetchall()
    entries = [
        {
            "lemma_id": int(row["lemma_id"]),
            "state": row["state"],
            "form": row["form"] or "",
            "charcode": row["charcode"] or "",
        }
        for row in rows
    ]
    return render_template(
        "admin/quest_vocabulary.html",
        entries=entries,
    )


__all__ = ["bp"]
