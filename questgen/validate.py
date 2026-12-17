"""Validation primitives and authoring-content checks.

``ValidationIssue``/``ValidationReport`` are shared by every phase.  The
line/episode checks at the bottom enforce the authoring rules that go beyond
what Pydantic can express per field: episode ordering, target references,
review gates, Hebrew-only text, and quiz references.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from questgen.content import (
    LineBundle,
    line_path,
    list_episode_files,
)
from questgen.schemas import (
    PET_NAME_TOKEN,
    Episode,
    GenderedText,
    Line,
    Quiz,
)
from questgen.store import StoreError, read_json

Severity = Literal["error", "warning"]

LATIN_LETTERS = re.compile(r"[A-Za-z]")
HEBREW_LETTERS = re.compile(r"[\u0590-\u05FF]")


@dataclass(frozen=True)
class ValidationIssue:
    code: str
    message: str
    severity: Severity = "error"
    path: str | None = None


@dataclass
class ValidationReport:
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [issue for issue in self.issues if issue.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def add(self, issue: ValidationIssue) -> None:
        self.issues.append(issue)

    def error(self, code: str, message: str, path: str | None = None) -> None:
        self.add(ValidationIssue(code, message, path=path))

    def warning(self, code: str, message: str, path: str | None = None) -> None:
        self.add(ValidationIssue(code, message, severity="warning", path=path))

    def extend(self, issues: list[ValidationIssue]) -> None:
        self.issues.extend(issues)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "issues": [
                {
                    "code": issue.code,
                    "message": issue.message,
                    "severity": issue.severity,
                    "path": issue.path,
                }
                for issue in self.issues
            ],
        }


def format_validation_report(report: ValidationReport, *, subject: str = "content") -> str:
    if not report.issues:
        return f"{subject}: OK"
    lines = []
    for issue in report.issues:
        location = f" {issue.path}" if issue.path else ""
        lines.append(f"{issue.severity}:{location} [{issue.code}] {issue.message}")
    return "\n".join(lines)


def validate_line_directory(line_dir: Path) -> ValidationReport:
    """Validate ``line.json`` and every episode file in a line directory."""
    report = ValidationReport()
    line_file = line_path(line_dir)

    try:
        raw_line = read_json(line_file)
    except StoreError as exc:
        report.error("read_error", str(exc), path=line_file.name)
        return report

    try:
        line = Line.model_validate(raw_line)
    except ValidationError as exc:
        _add_pydantic_issues(report, exc, prefix=line_file.name)
        return report

    check_line(line, report)

    files = list_episode_files(line_dir)
    episodes: dict[str, Episode] = {}
    for episode_id in line.episode_order:
        path = files.get(episode_id)
        relative = f"episodes/{episode_id}.json"
        if path is None:
            report.error(
                "missing_episode",
                f"episode listed in episode_order has no file: {episode_id}",
                path=relative,
            )
            continue
        try:
            episode = Episode.model_validate(read_json(path))
        except StoreError as exc:
            report.error("read_error", str(exc), path=relative)
            continue
        except ValidationError as exc:
            _add_pydantic_issues(report, exc, prefix=relative)
            continue

        if episode.episode_id != episode_id:
            report.error(
                "episode_id_mismatch",
                f"file name is {episode_id} but episode_id is {episode.episode_id}",
                path=relative,
            )
        episodes[episode_id] = episode
        check_episode(episode, line, report, prefix=relative)

    for orphan in sorted(set(files) - set(line.episode_order)):
        report.error(
            "unlisted_episode",
            f"episode file is not listed in episode_order: {orphan}",
            path=f"episodes/{files[orphan].name}",
        )

    return report


def validate_line_bundle(bundle: LineBundle) -> ValidationReport:
    """Validate an already-loaded bundle."""
    report = ValidationReport()
    check_line(bundle.line, report)
    for episode_id in bundle.line.episode_order:
        episode = bundle.episodes.get(episode_id)
        if episode is None:
            report.error(
                "missing_episode",
                f"episode listed in episode_order is not loaded: {episode_id}",
                path=f"episodes/{episode_id}.json",
            )
            continue
        prefix = f"episodes/{bundle.episode_paths[episode_id].name}"
        check_episode(episode, bundle.line, report, prefix=prefix)
    return report


def check_line(line: Line, report: ValidationReport) -> None:
    if line.review.summary == "approved":
        for locale, text in (("en", line.locales.en), ("he", line.locales.he)):
            if not text.title.strip():
                report.error(
                    "missing_title",
                    f"approved line summary requires a {locale} title",
                    path=f"locales.{locale}.title",
                )
            if not text.summary.strip():
                report.error(
                    "missing_summary",
                    f"approved line summary requires a {locale} summary",
                    path=f"locales.{locale}.summary",
                )

    _check_hebrew_text(
        line.locales.he.summary,
        report,
        path="locales.he.summary",
        approved=line.review.summary == "approved",
    )
    if HEBREW_LETTERS.search(line.locales.en.summary):
        report.warning(
            "english_summary_hebrew",
            "the English summary contains Hebrew letters",
            path="locales.en.summary",
        )


def check_episode(
    episode: Episode,
    line: Line,
    report: ValidationReport,
    *,
    prefix: str = "",
) -> None:
    def issue_path(field_path: str) -> str:
        return f"{prefix}:{field_path}" if prefix else field_path

    sentence_keys = [sentence.key for sentence in episode.sentences]
    duplicate_keys = sorted({key for key in sentence_keys if sentence_keys.count(key) > 1})
    for key in duplicate_keys:
        report.error(
            "duplicate_sentence_key",
            f"sentence key is used more than once: {key}",
            path=issue_path("sentences"),
        )
    known_keys = set(sentence_keys)

    seen_senses: set[int] = set()
    for index, target in enumerate(episode.targets):
        if target.sentence_key is not None and target.sentence_key not in known_keys:
            report.error(
                "unknown_target_sentence",
                f"target points at a missing sentence key: {target.sentence_key}",
                path=issue_path(f"targets[{index}].sentence_key"),
            )
        if target.sense_id in seen_senses:
            report.warning(
                "duplicate_target",
                f"sense id is targeted more than once: {target.sense_id}",
                path=issue_path(f"targets[{index}].sense_id"),
            )
        seen_senses.add(target.sense_id)

    pets = [character for character in episode.characters if character.role == "pet"]
    if len(pets) != 1:
        report.error(
            "pet_character_count",
            "an episode must list exactly one pet character",
            path=issue_path("characters"),
        )
    elif pets[0].name != PET_NAME_TOKEN:
        report.warning(
            "pet_character_name",
            f"the pet character should be named {PET_NAME_TOKEN}",
            path=issue_path("characters"),
        )

    character_names: set[str] = set()
    for index, character in enumerate(episode.characters):
        if character.role == "supporting" and character.gender is None:
            report.error(
                "supporting_character_gender",
                f"supporting character has no gender: {character.name}",
                path=issue_path(f"characters[{index}].gender"),
            )
        if character.name in character_names:
            report.warning(
                "duplicate_character",
                f"character is listed more than once: {character.name}",
                path=issue_path(f"characters[{index}].name"),
            )
        character_names.add(character.name)

    english_approved = episode.review.english == "approved"
    hebrew_approved = episode.review.hebrew == "approved"

    if hebrew_approved and not english_approved:
        report.error(
            "hebrew_before_english",
            "Hebrew cannot be approved before English is approved",
            path=issue_path("review.hebrew"),
        )

    if english_approved:
        if not episode.sentences:
            report.error(
                "empty_story",
                "an approved episode needs at least one English sentence",
                path=issue_path("sentences"),
            )
        for index, sentence in enumerate(episode.sentences):
            if not sentence.variants.en.male.strip() or not sentence.variants.en.female.strip():
                report.error(
                    "empty_english_variant",
                    f"sentence {sentence.key} has an empty English variant",
                    path=issue_path(f"sentences[{index}].variants.en"),
                )

    if hebrew_approved:
        if not episode.title.he.strip():
            report.error(
                "missing_hebrew_title",
                "approved Hebrew requires a Hebrew episode title",
                path=issue_path("title.he"),
            )
        for index, sentence in enumerate(episode.sentences):
            if sentence.variants.he is None:
                report.error(
                    "missing_hebrew_variant",
                    f"sentence {sentence.key} has no Hebrew variant",
                    path=issue_path(f"sentences[{index}].variants.he"),
                )
                continue
            if sentence.hebrew_stale:
                report.error(
                    "stale_hebrew",
                    f"sentence {sentence.key} is marked stale",
                    path=issue_path(f"sentences[{index}].hebrew_stale"),
                )
            _check_gendered_hebrew(
                sentence.variants.he,
                report,
                path=issue_path(f"sentences[{index}].variants.he"),
                approved=True,
            )

    for locale, quiz in (("en", episode.quizzes.en), ("he", episode.quizzes.he)):
        _check_quiz(
            quiz,
            known_keys,
            report,
            path=issue_path(f"quizzes.{locale}"),
        )
        status = getattr(episode.review.quiz, locale)
        if status == "approved":
            if not quiz.questions:
                report.error(
                    "empty_quiz",
                    f"the {locale} quiz is approved but has no questions",
                    path=issue_path(f"quizzes.{locale}.questions"),
                )
            if locale == "en" and not english_approved:
                report.error(
                    "quiz_before_english",
                    "the English quiz cannot be approved before English",
                    path=issue_path("review.quiz.en"),
                )
            if locale == "he" and not hebrew_approved:
                report.error(
                    "quiz_before_hebrew",
                    "the Hebrew quiz cannot be approved before Hebrew",
                    path=issue_path("review.quiz.he"),
                )


def _check_quiz(
    quiz: Quiz,
    known_sentence_keys: set[str],
    report: ValidationReport,
    *,
    path: str,
) -> None:
    for index, question in enumerate(quiz.questions):
        question_path = f"{path}.questions[{index}]"
        sentence_id = getattr(question, "sentence_id", None)
        if sentence_id is not None and sentence_id not in known_sentence_keys:
            report.error(
                "unknown_quiz_sentence",
                f"quiz references a missing sentence key: {sentence_id}",
                path=f"{question_path}.sentence_id",
            )
        if question.type == "cloze":
            if question.accepted_answers and question.answer not in question.accepted_answers:
                report.warning(
                    "cloze_answer_not_accepted",
                    "the cloze answer is not in accepted_answers",
                    path=f"{question_path}.accepted_answers",
                )
        elif question.type in ("multiple_choice", "definition"):
            if question.answer not in question.options:
                report.warning(
                    f"{question.type}_answer_not_in_options",
                    f"the {question.type} answer is not one of the options",
                    path=f"{question_path}.answer",
                )
        elif question.type == "count_sequence":
            if question.answer not in question.options:
                report.warning(
                    "count_sequence_answer_not_in_options",
                    "the count_sequence answer does not match any ordered option",
                    path=f"{question_path}.answer",
                )


def _check_hebrew_text(
    text: str,
    report: ValidationReport,
    *,
    path: str,
    approved: bool,
) -> None:
    if not text.strip():
        return
    # The pet-name placeholder is ASCII and substituted at runtime; validate
    # the sentence without it so it is not mistaken for Latin text.
    stripped = text.replace(PET_NAME_TOKEN, " ")
    if LATIN_LETTERS.search(stripped):
        report.add(
            ValidationIssue(
                code="hebrew_latin_text",
                message="Hebrew text contains Latin letters",
                severity="error" if approved else "warning",
                path=path,
            )
        )


def _check_gendered_hebrew(
    text: GenderedText,
    report: ValidationReport,
    *,
    path: str,
    approved: bool,
) -> None:
    _check_hebrew_text(text.male, report, path=f"{path}.male", approved=approved)
    _check_hebrew_text(text.female, report, path=f"{path}.female", approved=approved)


def validation_error_issues(
    exc: ValidationError,
    *,
    prefix: str = "",
) -> list[ValidationIssue]:
    """Convert a Pydantic validation error into report issues with field paths."""
    issues: list[ValidationIssue] = []
    for error in exc.errors():
        location = _format_location(error.get("loc", ()))
        path = f"{prefix}:{location}" if prefix and location else prefix or location
        issues.append(
            ValidationIssue(
                code="schema",
                message=str(error.get("msg", "invalid value")),
                path=path or None,
            )
        )
    return issues


def _add_pydantic_issues(
    report: ValidationReport,
    exc: ValidationError,
    *,
    prefix: str,
) -> None:
    report.extend(validation_error_issues(exc, prefix=prefix))


def _format_location(location: Any) -> str:
    parts = list(location)
    rendered = ""
    for part in parts:
        if isinstance(part, int):
            rendered += f"[{part}]"
        else:
            rendered += ("." if rendered else "") + str(part)
    return rendered


__all__ = [
    "Severity",
    "ValidationIssue",
    "ValidationReport",
    "check_episode",
    "check_line",
    "format_validation_report",
    "validate_line_bundle",
    "validate_line_directory",
    "validation_error_issues",
]
