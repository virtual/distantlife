"""English draft generation for one episode.

The task renders a prompt, asks the configured model for structured JSON,
validates the result (empty rows, sentence length, target coverage, rare
words), and retries with the validation errors appended.  It never writes to
disk; the CLI owns loading, saving, and review-state transitions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

from pydantic import Field, ValidationError

from questgen.client import LLMClient
from questgen.config import Config
from questgen.prompts import render_prompt
from questgen.schemas import (
    PET_NAME_TOKEN,
    AuthoringModel,
    Episode,
    GenderedText,
    GenerationMetadata,
    Line,
    LLMOptions,
    Sentence,
    SentenceVariants,
)
from questgen.validate import (
    ValidationReport,
    format_validation_report,
    validation_error_issues,
)
from questgen.vocabulary import VocabularyTarget

ENGLISH_PROMPT_NAME = "english_generate.j2"
ENGLISH_PROMPT_VERSION = "english-v1"
MIN_SENTENCES = 3
MAX_SENTENCES = 8
MAX_SENTENCE_WORDS = 14
RARE_WORD_ZIPF = 2.5

SYSTEM_PROMPT = (
    "You write short A2 English stories for a children's Hebrew-learning quest. "
    "Return only the JSON object requested by the user. Use simple present or "
    "simple past sentences and never add explanations or markdown."
)

_WORD_RE = re.compile(r"[a-z0-9']+")


class EnglishSentenceDraft(AuthoringModel):
    male: str
    female: str
    targets: list[int] = Field(default_factory=list)


class EnglishDraft(AuthoringModel):
    sentences: list[EnglishSentenceDraft] = Field(min_length=1, max_length=12)


class EnglishGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        report: ValidationReport,
        prompt: str,
        attempts: int,
    ) -> None:
        super().__init__(message)
        self.report = report
        self.prompt = prompt
        self.attempts = attempts


@dataclass
class EnglishGeneration:
    sentences: list[Sentence]
    report: ValidationReport
    attempts: int
    prompt: str


def generate_english(
    *,
    client: LLMClient,
    config: Config,
    line: Line,
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    max_attempts: int | None = None,
) -> EnglishGeneration:
    """Generate and validate English sentences for an episode."""
    existing_keys = [sentence.key for sentence in episode.sentences]
    base_prompt = render_english_prompt(
        config=config,
        line=line,
        episode=episode,
        targets=targets,
        existing_keys=existing_keys,
    )
    attempts = max_attempts if max_attempts is not None else config.llm.max_retries + 1
    attempts = max(1, attempts)
    user_prompt = base_prompt
    last_report = ValidationReport()

    options = LLMOptions(
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        num_ctx=config.generation.num_ctx,
    ).to_ollama_options()
    schema = EnglishDraft.model_json_schema()

    for attempt in range(1, attempts + 1):
        raw = client.generate(
            model=config.models.english,
            system=SYSTEM_PROMPT,
            user=user_prompt,
            schema=schema,
            options=options,
        )
        try:
            draft = EnglishDraft.model_validate(raw)
        except ValidationError as exc:
            last_report = ValidationReport()
            last_report.extend(validation_error_issues(exc))
            user_prompt = _retry_prompt(base_prompt, last_report)
            continue

        sentences = draft_to_sentences(draft, episode, existing_keys)
        report = validate_english_sentences(
            sentences,
            episode,
            targets,
            enforce_sentence_count=True,
        )
        if report.ok:
            return EnglishGeneration(
                sentences=sentences,
                report=report,
                attempts=attempt,
                prompt=base_prompt,
            )
        last_report = report
        user_prompt = _retry_prompt(base_prompt, report)

    raise EnglishGenerationError(
        f"model output failed validation after {attempts} attempt(s)",
        report=last_report,
        prompt=base_prompt,
        attempts=attempts,
    )


def render_english_prompt(
    *,
    config: Config,
    line: Line,
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    existing_keys: Sequence[str],
) -> str:
    return render_prompt(
        config,
        ENGLISH_PROMPT_NAME,
        build_prompt_context(line, episode, targets, existing_keys),
    )


def build_prompt_context(
    line: Line,
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    existing_keys: Sequence[str],
) -> dict[str, Any]:
    by_sense = {target.sense_id: target for target in targets}
    prompt_targets = []
    for target in episode.targets:
        resolved = by_sense.get(target.sense_id)
        if resolved is None:
            continue
        prompt_targets.append(
            {
                "sense_id": resolved.sense_id,
                "english": resolved.english or "(missing English form)",
                "hebrew": resolved.hebrew,
                "sentence_key": target.sentence_key,
                "slot": _target_slot(target.sentence_key, existing_keys),
            }
        )

    characters = [
        {"name": c.name, "role": c.role, "gender": c.gender}
        for c in episode.characters
    ]
    if not characters:
        characters = [{"name": PET_NAME_TOKEN, "role": "pet", "gender": None}]

    return {
        "line_title": line.locales.en.title or line.quest_line_id,
        "quest_line_id": line.quest_line_id,
        "theme": line.theme or "(none)",
        "level": line.level,
        "storyline": episode.storyline_en or "(no storyline yet)",
        "characters": characters,
        "pet_token": PET_NAME_TOKEN,
        "min_sentences": MIN_SENTENCES,
        "max_sentences": MAX_SENTENCES,
        "max_words": MAX_SENTENCE_WORDS,
        "targets": prompt_targets,
        "existing_keys": list(existing_keys),
    }


def draft_to_sentences(
    draft: EnglishDraft,
    episode: Episode,
    existing_keys: Sequence[str],
) -> list[Sentence]:
    old_by_key = {sentence.key: sentence for sentence in episode.sentences}
    next_number = _next_sentence_number(existing_keys)
    sentences: list[Sentence] = []

    for index, generated in enumerate(draft.sentences):
        if index < len(existing_keys):
            key = existing_keys[index]
        else:
            key = f"s{next_number}"
            next_number += 1

        old = old_by_key.get(key)
        hebrew = old.variants.he if old is not None else None
        english = GenderedText(male=generated.male.strip(), female=generated.female.strip())
        stale = bool(
            hebrew is not None and old is not None and old.variants.en != english
        )
        if old is not None and old.hebrew_stale:
            stale = True
        sentences.append(
            Sentence(
                key=key,
                variants=SentenceVariants(en=english, he=hebrew),
                hebrew_stale=stale,
            )
        )
    return sentences


def validate_english_sentences(
    sentences: Sequence[Sentence],
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    *,
    enforce_sentence_count: bool = False,
) -> ValidationReport:
    report = ValidationReport()

    if not sentences:
        report.error("empty_story", "the episode has no English sentences", path="sentences")

    keys = [sentence.key for sentence in sentences]
    for key in sorted({key for key in keys if keys.count(key) > 1}):
        report.error(
            "duplicate_sentence_key",
            f"sentence key is used more than once: {key}",
            path="sentences",
        )

    if enforce_sentence_count:
        if len(sentences) < MIN_SENTENCES:
            report.error(
                "too_few_sentences",
                f"expected at least {MIN_SENTENCES} sentences, got {len(sentences)}",
                path="sentences",
            )
        elif len(sentences) > MAX_SENTENCES:
            report.error(
                "too_many_sentences",
                f"expected at most {MAX_SENTENCES} sentences, got {len(sentences)}",
                path="sentences",
            )

    for index, sentence in enumerate(sentences):
        path = f"sentences[{index}].variants.en"
        if not sentence.variants.en.male.strip():
            report.error("empty_english_variant", "the male variant is empty", path=f"{path}.male")
        if not sentence.variants.en.female.strip():
            report.error(
                "empty_english_variant",
                "the female variant is empty",
                path=f"{path}.female",
            )
        for variant, text in (
            ("male", sentence.variants.en.male),
            ("female", sentence.variants.en.female),
        ):
            words = _word_count(text)
            if words > MAX_SENTENCE_WORDS:
                report.warning(
                    "sentence_too_long",
                    f"{words} words exceeds the {MAX_SENTENCE_WORDS}-word A2 target",
                    path=f"{path}.{variant}",
                )

    _check_target_coverage(sentences, targets, episode, report)
    _check_rare_words(sentences, episode, targets, report)
    _warn_removed_quiz_sentences(sentences, episode, report)
    return report


def apply_english_generation(
    line: Line,
    episode: Episode,
    generation: EnglishGeneration,
    *,
    config: Config,
    client: LLMClient,
) -> tuple[Line, Episode]:
    """Return updated copies with the draft applied and downstream state marked stale."""
    updated_episode = episode.model_copy(deep=True)
    updated_episode.sentences = generation.sentences
    updated_episode.review.english = "generated"
    updated_episode.generation = GenerationMetadata(
        model=config.models.english,
        prompt_version=ENGLISH_PROMPT_VERSION,
        generated_at=datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        model_digest=_model_digest(client, config.models.english),
    )

    if any(sentence.variants.he is not None for sentence in updated_episode.sentences):
        if updated_episode.review.hebrew in ("generated", "reviewed", "approved"):
            updated_episode.review.hebrew = "stale"

    for locale in ("en", "he"):
        quiz = getattr(updated_episode.quizzes, locale)
        status = getattr(updated_episode.review.quiz, locale)
        if quiz.questions and status in ("generated", "reviewed", "approved"):
            setattr(updated_episode.review.quiz, locale, "stale")

    updated_line = line.model_copy(deep=True)
    if updated_line.review.summary in ("approved", "generated"):
        updated_line.review.summary = "stale"
    return updated_line, updated_episode


def format_generation_issues(report: ValidationReport) -> str:
    if not report.issues:
        return ""
    return format_validation_report(report, subject="english")


def _check_target_coverage(
    sentences: Sequence[Sentence],
    targets: Sequence[VocabularyTarget],
    episode: Episode,
    report: ValidationReport,
) -> None:
    by_key = {sentence.key: sentence for sentence in sentences}
    pins = {target.sense_id: target.sentence_key for target in episode.targets}
    for target in targets:
        if not target.english:
            continue
        sentence_key = pins.get(target.sense_id)
        if sentence_key is not None:
            sentence = by_key.get(sentence_key)
            if sentence is None:
                report.error(
                    "target_pin_missing",
                    f"pinned target {target.sense_id} references missing key "
                    f"{sentence_key}",
                    path=f"targets[sense_id={target.sense_id}]",
                )
                continue
            for variant, text in (
                ("male", sentence.variants.en.male),
                ("female", sentence.variants.en.female),
            ):
                if not _contains_target(text, target.english):
                    report.error(
                        "target_not_in_pinned_sentence",
                        f'target "{target.english}" is missing from {variant} '
                        f"variant of {sentence_key}",
                        path=f"sentences[{sentence.key}].variants.en.{variant}",
                    )
            continue

        for variant in ("male", "female"):
            found = any(
                _contains_target(getattr(sentence.variants.en, variant), target.english)
                for sentence in sentences
            )
            if not found:
                report.error(
                    "target_missing",
                    f'target "{target.english}" (sense {target.sense_id}) is not used '
                    f"in the {variant} variants",
                    path=f"targets[sense_id={target.sense_id}]",
                )


def _check_rare_words(
    sentences: Sequence[Sentence],
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    report: ValidationReport,
) -> None:
    try:
        from wordfreq import zipf_frequency
    except ImportError:
        return

    target_words = {
        word
        for target in targets
        if target.english
        for word in _words(target.english)
    }
    name_words = {
        word
        for character in episode.characters
        for word in _words(character.name.replace(PET_NAME_TOKEN, "pet"))
    }
    seen: set[str] = set()

    for index, sentence in enumerate(sentences):
        for variant, text in (
            ("male", sentence.variants.en.male),
            ("female", sentence.variants.en.female),
        ):
            for word in _words(text):
                if len(word) < 4 or word in seen:
                    continue
                if word in target_words or word in name_words:
                    continue
                if zipf_frequency(word, "en") < RARE_WORD_ZIPF:
                    seen.add(word)
                    report.warning(
                        "rare_english_word",
                        f'"{word}" is rare for A2; consider a simpler word',
                        path=f"sentences[{index}].variants.en.{variant}",
                    )


def _warn_removed_quiz_sentences(
    sentences: Sequence[Sentence],
    episode: Episode,
    report: ValidationReport,
) -> None:
    keys = {sentence.key for sentence in sentences}
    for locale, quiz in (("en", episode.quizzes.en), ("he", episode.quizzes.he)):
        for question in quiz.questions:
            sentence_id = getattr(question, "sentence_id", None)
            if sentence_id is not None and sentence_id not in keys:
                report.warning(
                    "quiz_sentence_removed",
                    f"the {locale} quiz references {sentence_id}, which is no longer "
                    "in the generated draft",
                    path=f"quizzes.{locale}",
                )


def _contains_target(text: str, form: str) -> bool:
    words = _words(text)
    form_words = _words(form)
    if not form_words:
        return True
    if len(form_words) > 1:
        phrase = " ".join(form_words)
        return phrase in " ".join(words)
    target = form_words[0]
    for word in words:
        if word == target:
            return True
        # Approximate English inflection/derivation: hunger -> hungry,
        # garden -> gardening, seed -> seeds.
        if (
            len(target) >= 4
            and word.startswith(target[:4])
            and abs(len(word) - len(target)) <= 4
        ):
            return True
    return False


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.replace(PET_NAME_TOKEN, "pet").lower())


def _word_count(text: str) -> int:
    return len(_words(text))


def _target_slot(sentence_key: str | None, existing_keys: Sequence[str]) -> int | None:
    if sentence_key is None:
        return None
    if sentence_key in existing_keys:
        return list(existing_keys).index(sentence_key) + 1
    match = re.fullmatch(r"s(\d+)", sentence_key)
    return int(match.group(1)) if match else None


def _next_sentence_number(existing_keys: Sequence[str]) -> int:
    numbers = []
    for key in existing_keys:
        match = re.fullmatch(r"s(\d+)", key)
        if match:
            numbers.append(int(match.group(1)))
    return max(numbers, default=0) + 1


def _retry_prompt(base_prompt: str, report: ValidationReport) -> str:
    lines = []
    for issue in report.errors:
        location = f"{issue.path}: " if issue.path else ""
        lines.append(f"- {location}{issue.message}")
    return (
        f"{base_prompt}\n\nThe previous response was rejected:\n"
        + "\n".join(lines)
        + "\nReturn a corrected JSON object."
    )


def _model_digest(client: LLMClient, model: str) -> str | None:
    try:
        models = client.list_models()
    except Exception:  # metadata lookup must never fail generation
        return None
    for info in models:
        if info.name == model or info.name.split(":")[0] == model:
            return info.digest
    return None


__all__ = [
    "ENGLISH_PROMPT_NAME",
    "ENGLISH_PROMPT_VERSION",
    "MAX_SENTENCES",
    "MAX_SENTENCE_WORDS",
    "MIN_SENTENCES",
    "SYSTEM_PROMPT",
    "EnglishDraft",
    "EnglishGeneration",
    "EnglishGenerationError",
    "EnglishSentenceDraft",
    "apply_english_generation",
    "build_prompt_context",
    "draft_to_sentences",
    "format_generation_issues",
    "generate_english",
    "render_english_prompt",
    "validate_english_sentences",
]
