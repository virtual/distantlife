"""Line-level summary generation and validation.

Summaries are generated from approved story sentences in one locale at a
time.  The English summary is derived only from English sentences and the
Hebrew summary only from Hebrew sentences, so the two never drift into a
mixed-language paragraph.  A digest of the ordered source sentences is stored
with the summary so later story edits can be detected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Sequence

from pydantic import ValidationError

from questgen.client import LLMClient
from questgen.config import Config
from questgen.hebrew_text import (
    has_hebrew_letters,
    has_latin_letters,
    has_parenthetical,
    hebrew_tokens,
)
from questgen.prompts import render_prompt
from questgen.schemas import (
    PET_NAME_TOKEN,
    AuthoringModel,
    Episode,
    GenerationMetadata,
    Line,
    LineSummaryGeneration,
    LLMOptions,
)
from questgen.store import content_hash
from questgen.tasks.common import model_digest, retry_prompt, utc_timestamp
from questgen.validate import ValidationReport, validation_error_issues

SUMMARY_PROMPT_NAME = "summary_generate.j2"
SUMMARY_PROMPT_VERSION = "summary-v1"

SYSTEM_PROMPT = (
    "You write short summaries of children's stories in the requested language. "
    "Return only the JSON object requested by the user. Never mix languages or "
    "add explanations, transliteration, or glosses."
)

MIN_SUMMARY_SENTENCES = 1
MAX_SUMMARY_SENTENCES = 3
MAX_SUMMARY_WORDS = 50
WARN_TOO_SHORT = 6

ENGLISH_WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")

SUPPORTED_LOCALES = ("en", "he")


class SummaryDraft(AuthoringModel):
    summary: str


class SummaryGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        report: ValidationReport,
        locale: str,
        attempts: int = 0,
    ) -> None:
        super().__init__(message)
        self.report = report
        self.locale = locale
        self.attempts = attempts


@dataclass
class SummaryGeneration:
    text: str
    locale: str
    source_digest: str
    report: ValidationReport
    attempts: int


def generate_summary(
    *,
    client: LLMClient,
    config: Config,
    line: Line,
    episodes: Mapping[str, Episode],
    locale: str,
    max_attempts: int | None = None,
) -> SummaryGeneration:
    """Generate and validate one locale's summary for a quest line."""
    if locale not in SUPPORTED_LOCALES:
        raise ValueError(f"unsupported summary locale: {locale}")

    report = ValidationReport()
    _check_approved_sources(line, episodes, locale, report)
    if not report.ok:
        raise SummaryGenerationError(
            f"{locale} story is not ready for summary generation",
            report=report,
            locale=locale,
        )

    prompt = render_summary_prompt(
        config=config,
        line=line,
        episodes=episodes,
        locale=locale,
    )
    attempts_allowed = (
        max_attempts if max_attempts is not None else config.llm.max_retries + 1
    )
    attempts_allowed = max(1, attempts_allowed)
    options = LLMOptions(
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        num_ctx=config.generation.num_ctx,
    ).to_ollama_options()
    schema = SummaryDraft.model_json_schema()
    user_prompt = prompt
    last_report = ValidationReport()

    for attempt in range(1, attempts_allowed + 1):
        raw = client.generate(
            model=config.models.summary,
            system=SYSTEM_PROMPT,
            user=user_prompt,
            schema=schema,
            options=options,
        )
        try:
            draft = SummaryDraft.model_validate(raw)
        except ValidationError as exc:
            last_report = ValidationReport()
            last_report.extend(validation_error_issues(exc))
            user_prompt = retry_prompt(prompt, last_report)
            continue

        text = draft.summary.strip()
        last_report = validate_summary_text(text, locale)
        if last_report.ok:
            return SummaryGeneration(
                text=text,
                locale=locale,
                source_digest=summary_source_digest(line, episodes, locale),
                report=last_report,
                attempts=attempt,
            )
        user_prompt = retry_prompt(prompt, last_report)

    raise SummaryGenerationError(
        f"{locale} summary failed validation",
        report=last_report,
        locale=locale,
        attempts=attempts_allowed,
    )


def render_summary_prompt(
    *,
    config: Config,
    line: Line,
    episodes: Mapping[str, Episode],
    locale: str,
) -> str:
    return render_prompt(
        config,
        SUMMARY_PROMPT_NAME,
        build_summary_prompt_context(line, episodes, locale),
    )


def build_summary_prompt_context(
    line: Line,
    episodes: Mapping[str, Episode],
    locale: str,
) -> dict[str, object]:
    language_name = "Hebrew" if locale == "he" else "English"
    title = (
        line.locales.he.title
        if locale == "he" and line.locales.he.title
        else line.locales.en.title
    )
    return {
        "line_title": title or line.quest_line_id,
        "quest_line_id": line.quest_line_id,
        "theme": line.theme or "(none)",
        "level": line.level,
        "locale": locale,
        "language_name": language_name,
        "pet_token": PET_NAME_TOKEN,
        "min_sentences": MIN_SUMMARY_SENTENCES,
        "max_sentences": MAX_SUMMARY_SENTENCES,
        "max_words": MAX_SUMMARY_WORDS,
        "episodes": [
            {
                "episode_id": episode_id,
                "sentences": [
                    {
                        "key": sentence.key,
                        "text": _source_text(sentence, locale),
                    }
                    for sentence in episodes[episode_id].sentences
                ],
            }
            for episode_id in line.episode_order
        ],
    }


def summary_source_digest(
    line: Line,
    episodes: Mapping[str, Episode],
    locale: str,
) -> str:
    """Hash the ordered, locale-specific story sentences behind a summary."""
    rows = []
    for episode_id in line.episode_order:
        episode = episodes[episode_id]
        for sentence in episode.sentences:
            variants = (
                sentence.variants.he
                if locale == "he"
                else sentence.variants.en
            )
            rows.append(
                {
                    "episode_id": episode_id,
                    "key": sentence.key,
                    "male": variants.male if variants else None,
                    "female": variants.female if variants else None,
                }
            )
    return content_hash(rows)


def validate_summary(
    line: Line,
    episodes: Mapping[str, Episode],
    locale: str,
    *,
    check_stale: bool = True,
) -> ValidationReport:
    if locale not in SUPPORTED_LOCALES:
        raise ValueError(f"unsupported summary locale: {locale}")

    report = ValidationReport()
    text = line.locales.he.summary if locale == "he" else line.locales.en.summary
    report.extend(validate_summary_text(text, locale).issues)

    if check_stale:
        if line.review.summary == "stale":
            report.error(
                "summary_stale",
                "the source story changed since the summary was approved",
                path="review.summary",
            )
        metadata = None
        if line.summary_generation is not None:
            metadata = (
                line.summary_generation.he
                if locale == "he"
                else line.summary_generation.en
            )
        if metadata is not None and metadata.source_digest:
            current = summary_source_digest(line, episodes, locale)
            if current != metadata.source_digest:
                report.error(
                    "summary_source_changed",
                    "the story changed since this summary was generated",
                    path=f"locales.{locale}.summary",
                )

    return report


def validate_summaries(
    line: Line,
    episodes: Mapping[str, Episode],
    locales: Sequence[str] = SUPPORTED_LOCALES,
) -> ValidationReport:
    """Validate several locales, reporting line-wide issues only once."""
    report = ValidationReport()
    seen: set[tuple[str, str, str | None]] = set()
    for locale in locales:
        for issue in validate_summary(line, episodes, locale).issues:
            key = (issue.code, issue.message, issue.path)
            if key in seen:
                continue
            seen.add(key)
            report.add(issue)
    return report


def validate_summary_text(text: str, locale: str) -> ValidationReport:
    report = ValidationReport()
    if not text.strip():
        report.error("empty_summary", "the summary is empty")
        return report

    stripped = text.replace(PET_NAME_TOKEN, " ")
    if locale == "en":
        if has_hebrew_letters(stripped):
            report.error(
                "english_summary_hebrew_text",
                "the English summary contains Hebrew text",
            )
        words = _english_word_count(stripped)
    elif locale == "he":
        if has_latin_letters(stripped):
            report.error(
                "hebrew_summary_latin_text",
                "the Hebrew summary contains Latin letters or transliteration",
            )
        if has_parenthetical(stripped):
            report.error(
                "hebrew_summary_parenthetical",
                "the Hebrew summary contains a parenthetical gloss",
            )
        if not has_hebrew_letters(stripped):
            report.error(
                "hebrew_summary_missing_letters",
                "the Hebrew summary does not contain Hebrew letters",
            )
        words = len(hebrew_tokens(stripped))
    else:
        raise ValueError(f"unsupported summary locale: {locale}")

    if words > MAX_SUMMARY_WORDS:
        report.warning(
            "summary_too_long",
            f"the summary has {words} words; keep it at {MAX_SUMMARY_WORDS} or fewer",
        )
    elif words < WARN_TOO_SHORT:
        report.warning(
            "summary_too_short",
            f"the summary has only {words} words",
        )
    return report


def apply_summary_generation(
    line: Line,
    generation: SummaryGeneration,
    *,
    config: Config,
    client: LLMClient,
) -> Line:
    updated = line.model_copy(deep=True)
    if generation.locale == "he":
        updated.locales.he.summary = generation.text
    else:
        updated.locales.en.summary = generation.text
    updated.review.summary = "generated"

    metadata = GenerationMetadata(
        model=config.models.summary,
        prompt_version=SUMMARY_PROMPT_VERSION,
        generated_at=utc_timestamp(),
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        model_digest=model_digest(client, config.models.summary),
        source_digest=generation.source_digest,
    )
    current = updated.summary_generation or LineSummaryGeneration()
    if generation.locale == "he":
        current.he = metadata
    else:
        current.en = metadata
    updated.summary_generation = current
    return updated


def _check_approved_sources(
    line: Line,
    episodes: Mapping[str, Episode],
    locale: str,
    report: ValidationReport,
) -> None:
    for episode_id in line.episode_order:
        episode = episodes[episode_id]
        if locale == "he":
            status = episode.review.hebrew
            missing = [
                sentence.key
                for sentence in episode.sentences
                if sentence.variants.he is None
            ]
            if missing:
                report.error(
                    "missing_hebrew_variant",
                    f"episode {episode_id} has no Hebrew text for "
                    + ", ".join(missing),
                    path=f"episodes/{episode_id}.json",
                )
            if status != "approved":
                report.error(
                    "hebrew_story_not_approved",
                    f"episode {episode_id} Hebrew is {status!r}, not approved",
                    path=f"episodes/{episode_id}.json",
                )
        else:
            status = episode.review.english
            if status != "approved":
                report.error(
                    "english_story_not_approved",
                    f"episode {episode_id} English is {status!r}, not approved",
                    path=f"episodes/{episode_id}.json",
                )


def _source_text(sentence, locale: str) -> str:
    variants = sentence.variants.he if locale == "he" else sentence.variants.en
    if variants is None:
        return ""
    return variants.male or variants.female


def _english_word_count(text: str) -> int:
    return len(ENGLISH_WORD.findall(text))


__all__ = [
    "MAX_SUMMARY_SENTENCES",
    "MAX_SUMMARY_WORDS",
    "MIN_SUMMARY_SENTENCES",
    "SUMMARY_PROMPT_NAME",
    "SUMMARY_PROMPT_VERSION",
    "SUPPORTED_LOCALES",
    "SYSTEM_PROMPT",
    "SummaryDraft",
    "SummaryGeneration",
    "SummaryGenerationError",
    "apply_summary_generation",
    "build_summary_prompt_context",
    "generate_summary",
    "render_summary_prompt",
    "summary_source_digest",
    "validate_summaries",
    "validate_summary",
    "validate_summary_text",
]
