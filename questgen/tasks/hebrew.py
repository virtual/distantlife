"""Hebrew translation for one episode.

Translation is one model call per English sentence so alignment stays 1:1.
Each sentence is validated for Hebrew-only output and target coverage before
it is accepted; failed output is retried with the errors appended.  The task
never writes to disk.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from pydantic import ValidationError

from questgen.client import LLMClient
from questgen.config import Config
from questgen.hebrew_text import (
    contains_hebrew_target,
    has_hebrew_letters,
    has_latin_letters,
    has_parenthetical,
)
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
)
from questgen.tasks.common import model_digest, retry_prompt, utc_timestamp
from questgen.tasks.english import contains_english_target
from questgen.validate import (
    ValidationReport,
    validation_error_issues,
)
from questgen.vocabulary import VocabularyTarget

HEBREW_PROMPT_NAME = "hebrew_translate.j2"
HEBREW_PROMPT_VERSION = "hebrew-v1"

SYSTEM_PROMPT = (
    "You translate English story sentences into simple Hebrew for a children's "
    "Hebrew-learning quest. Return only the JSON object requested by the user. "
    "Never add explanations, transliteration, or glosses."
)


class HebrewSentenceDraft(AuthoringModel):
    male: str
    female: str


class HebrewTranslationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        report: ValidationReport,
        sentence_key: str | None = None,
        attempts: int = 0,
    ) -> None:
        super().__init__(message)
        self.report = report
        self.sentence_key = sentence_key
        self.attempts = attempts


@dataclass
class HebrewTranslation:
    sentences: list[Sentence]
    translated_keys: list[str]
    report: ValidationReport
    attempts: int


def translate_hebrew(
    *,
    client: LLMClient,
    config: Config,
    line: Line,
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    stale_only: bool = False,
    max_attempts: int | None = None,
) -> HebrewTranslation:
    """Translate missing or stale sentences as close to the original sentence as possible, 
    output language should only include the language translated to, 
    all other languages should not be used; preserve keys and array order."""
    if episode.review.english != "approved":
        report = ValidationReport()
        report.error(
            "english_not_approved",
            "English must be approved before Hebrew translation",
            path="review.english",
        )
        raise HebrewTranslationError(
            "English is not approved",
            report=report,
        )

    updated = episode.model_copy(deep=True)
    selected = [
        sentence
        for sentence in updated.sentences
        if not stale_only or sentence.variants.he is None or sentence.hebrew_stale
    ]
    if not selected:
        return HebrewTranslation(
            sentences=updated.sentences,
            translated_keys=[],
            report=ValidationReport(),
            attempts=0,
        )

    attempts_per_sentence = (
        max_attempts if max_attempts is not None else config.llm.max_retries + 1
    )
    attempts_per_sentence = max(1, attempts_per_sentence)
    options = LLMOptions(
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        num_ctx=config.generation.num_ctx,
    ).to_ollama_options()
    schema = HebrewSentenceDraft.model_json_schema()
    total_calls = 0
    translated_keys: list[str] = []

    for sentence in selected:
        prompt = render_hebrew_prompt(
            config=config,
            line=line,
            episode=episode,
            sentence=sentence,
            targets=targets,
        )
        user_prompt = prompt
        sentence_targets = targets_for_sentence(episode, sentence, targets)
        last_report = ValidationReport()

        for _ in range(attempts_per_sentence):
            total_calls += 1
            raw = client.generate(
                model=config.models.hebrew,
                system=SYSTEM_PROMPT,
                user=user_prompt,
                schema=schema,
                options=options,
            )
            try:
                draft = HebrewSentenceDraft.model_validate(raw)
            except ValidationError as exc:
                last_report = ValidationReport()
                last_report.extend(validation_error_issues(exc))
                user_prompt = retry_prompt(prompt, last_report)
                continue

            candidate = GenderedText(
                male=draft.male.strip(),
                female=draft.female.strip(),
            )
            last_report = validate_hebrew_sentence(
                candidate,
                sentence,
                sentence_targets,
            )
            if last_report.ok:
                sentence.variants.he = candidate
                sentence.hebrew_stale = False
                translated_keys.append(sentence.key)
                break
            user_prompt = retry_prompt(prompt, last_report)
        else:
            raise HebrewTranslationError(
                f"translation failed for {sentence.key}",
                report=last_report,
                sentence_key=sentence.key,
                attempts=attempts_per_sentence,
            )

    final_report = validate_hebrew_sentences(
        updated.sentences,
        episode,
        targets,
        require_complete=True,
    )
    if not final_report.ok:
        raise HebrewTranslationError(
            "translated episode failed Hebrew validation",
            report=final_report,
            attempts=total_calls,
        )

    return HebrewTranslation(
        sentences=updated.sentences,
        translated_keys=translated_keys,
        report=final_report,
        attempts=total_calls,
    )


def render_hebrew_prompt(
    *,
    config: Config,
    line: Line,
    episode: Episode,
    sentence: Sentence,
    targets: Sequence[VocabularyTarget],
) -> str:
    return render_prompt(
        config,
        HEBREW_PROMPT_NAME,
        build_hebrew_prompt_context(line, episode, sentence, targets),
    )


def build_hebrew_prompt_context(
    line: Line,
    episode: Episode,
    sentence: Sentence,
    targets: Sequence[VocabularyTarget],
) -> dict[str, object]:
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
        "sentence_key": sentence.key,
        "english_male": sentence.variants.en.male,
        "english_female": sentence.variants.en.female,
        "targets": [
            {
                "sense_id": target.sense_id,
                "english": target.english,
                "hebrew": target.hebrew or "(missing Hebrew form)",
            }
            for target in targets_for_sentence(episode, sentence, targets)
        ],
    }


def targets_for_sentence(
    episode: Episode,
    sentence: Sentence,
    targets: Sequence[VocabularyTarget],
) -> list[VocabularyTarget]:
    pins = {target.sense_id: target.sentence_key for target in episode.targets}
    selected: list[VocabularyTarget] = []
    for target in targets:
        pin = pins.get(target.sense_id)
        if pin == sentence.key:
            selected.append(target)
            continue
        if pin is not None:
            continue
        if target.english and (
            contains_english_target(sentence.variants.en.male, target.english)
            or contains_english_target(sentence.variants.en.female, target.english)
        ):
            selected.append(target)
    return selected


def validate_hebrew_sentence(
    text: GenderedText,
    sentence: Sentence,
    targets: Sequence[VocabularyTarget],
) -> ValidationReport:
    report = ValidationReport()
    base = f"sentences[{sentence.key}].variants.he"
    _check_variant(text.male, report, f"{base}.male")
    _check_variant(text.female, report, f"{base}.female")

    for target in targets:
        if not target.hebrew:
            continue
        for variant, value in (("male", text.male), ("female", text.female)):
            if not contains_hebrew_target(value, target.hebrew):
                report.error(
                    "hebrew_target_missing",
                    f'target "{target.hebrew}" (sense {target.sense_id}) is missing '
                    f"from the {variant} variant",
                    path=f"{base}.{variant}",
                )
    return report


def validate_hebrew_sentences(
    sentences: Sequence[Sentence],
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    *,
    require_complete: bool = True,
) -> ValidationReport:
    report = ValidationReport()

    english_keys = [sentence.key for sentence in episode.sentences]
    hebrew_keys = [sentence.key for sentence in sentences]
    if english_keys != hebrew_keys:
        report.error(
            "hebrew_alignment",
            "Hebrew sentence keys do not match the English sentence order",
            path="sentences",
        )

    for index, sentence in enumerate(sentences):
        base = f"sentences[{index}].variants.he"
        if sentence.variants.he is None:
            issue = ValidationReport()
            issue.error(
                "missing_hebrew_variant",
                f"sentence {sentence.key} has no Hebrew variant",
                path=base,
            )
            if require_complete:
                report.extend(issue.issues)
            else:
                for item in issue.issues:
                    report.warning(item.code, item.message, path=item.path)
            continue
        if sentence.hebrew_stale:
            report.error(
                "stale_hebrew",
                f"sentence {sentence.key} is marked stale",
                path=f"sentences[{index}].hebrew_stale",
            )
        _check_variant(sentence.variants.he.male, report, f"{base}.male")
        _check_variant(sentence.variants.he.female, report, f"{base}.female")

    _check_target_coverage(sentences, episode, targets, report)
    return report


def apply_hebrew_translation(
    line: Line,
    episode: Episode,
    translation: HebrewTranslation,
    *,
    config: Config,
    client: LLMClient,
) -> tuple[Line, Episode]:
    updated_episode = episode.model_copy(deep=True)
    updated_episode.sentences = translation.sentences
    updated_episode.review.hebrew = "generated"
    updated_episode.hebrew_generation = GenerationMetadata(
        model=config.models.hebrew,
        prompt_version=HEBREW_PROMPT_VERSION,
        generated_at=utc_timestamp(),
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        model_digest=model_digest(client, config.models.hebrew),
    )

    updated_line = line.model_copy(deep=True)
    if updated_line.review.summary in ("approved", "generated"):
        updated_line.review.summary = "stale"

    hebrew_quiz = updated_episode.quizzes.he
    quiz_status = updated_episode.review.quiz.he
    if hebrew_quiz.questions and quiz_status in ("generated", "reviewed", "approved"):
        updated_episode.review.quiz.he = "stale"

    return updated_line, updated_episode


def _check_variant(text: str, report: ValidationReport, path: str) -> None:
    if not text.strip():
        report.error("empty_hebrew_variant", "the Hebrew variant is empty", path=path)
        return
    # The pet-name placeholder is ASCII and contains braces.  It is valid
    # content and is substituted at runtime, so validate the sentence without it.
    stripped = text.replace(PET_NAME_TOKEN, " ")
    if has_latin_letters(stripped):
        report.error(
            "hebrew_latin_text",
            "Hebrew text contains Latin letters or transliteration: " + text,
            path=path,
        )
    if has_parenthetical(stripped):
        report.error(
            "hebrew_parenthetical",
            "Hebrew text contains a parenthetical gloss: " + text,
            path=path,
        )
    if not has_hebrew_letters(stripped):
        report.error(
            "hebrew_missing_letters",
            "the variant does not contain Hebrew letters: " + text,
            path=path,
        )


def _check_target_coverage(
    sentences: Sequence[Sentence],
    episode: Episode,
    targets: Sequence[VocabularyTarget],
    report: ValidationReport,
) -> None:
    by_key = {sentence.key: sentence for sentence in sentences}
    pins = {target.sense_id: target.sentence_key for target in episode.targets}
    for target in targets:
        if not target.hebrew:
            continue
        sentence_key = pins.get(target.sense_id)
        if sentence_key is not None:
            sentence = by_key.get(sentence_key)
            if sentence is None or sentence.variants.he is None:
                report.error(
                    "hebrew_target_pin_missing",
                    f"pinned target {target.sense_id} has no Hebrew sentence "
                    f"{sentence_key}",
                    path=f"targets[sense_id={target.sense_id}]",
                )
                continue
            for variant, text in (
                ("male", sentence.variants.he.male),
                ("female", sentence.variants.he.female),
            ):
                if not contains_hebrew_target(text, target.hebrew):
                    report.error(
                        "hebrew_target_not_in_pinned_sentence",
                        f'target "{target.hebrew}" is missing from {variant} '
                        f"variant of {sentence_key}",
                        path=f"sentences[{sentence_key}].variants.he.{variant}",
                    )
            continue

        for variant in ("male", "female"):
            found = any(
                sentence.variants.he is not None
                and contains_hebrew_target(
                    getattr(sentence.variants.he, variant),
                    target.hebrew,
                )
                for sentence in sentences
            )
            if not found:
                report.error(
                    "hebrew_target_missing",
                    f'target "{target.hebrew}" (sense {target.sense_id}) is not used '
                    f"in the {variant} variants",
                    path=f"targets[sense_id={target.sense_id}]",
                )


__all__ = [
    "HEBREW_PROMPT_NAME",
    "HEBREW_PROMPT_VERSION",
    "SYSTEM_PROMPT",
    "HebrewSentenceDraft",
    "HebrewTranslation",
    "HebrewTranslationError",
    "apply_hebrew_translation",
    "build_hebrew_prompt_context",
    "render_hebrew_prompt",
    "targets_for_sentence",
    "translate_hebrew",
    "validate_hebrew_sentence",
    "validate_hebrew_sentences",
]
