"""Per-locale quiz generation and validation.

Questions use the existing runtime shape and stable sentence keys.  Only the
requested learning locale is generated; the other locale's quiz is left
untouched.  Semantic checks go beyond Pydantic: sentence references, cloze
answers inside the source sentence, count-sequence ordering, and locale-only
text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from pydantic import Field, ValidationError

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
    ClozeQuestion,
    CountSequenceQuestion,
    Episode,
    EpisodeQuizGeneration,
    GenerationMetadata,
    Line,
    LLMOptions,
    MultipleChoiceQuestion,
    Question,
    Quiz,
    ReorderQuestion,
)
from questgen.store import content_hash
from questgen.tasks.common import model_digest, retry_prompt, utc_timestamp
from questgen.tasks.english import contains_english_target
from questgen.validate import ValidationReport, validation_error_issues
from questgen.vocabulary import VocabularyTarget

QUIZ_PROMPT_NAME = "quiz_generate.j2"
QUIZ_PROMPT_VERSION = "quiz-v1"

SYSTEM_PROMPT = (
    "You write short language-learning quizzes for children. Return only the "
    "JSON object requested by the user. Never add explanations, transliteration, "
    "or glosses."
)

MIN_QUESTIONS = 4
MAX_QUESTIONS = 8
MAX_BUILDING_STEPS = 7
QUIZ_TYPES = (
    "cloze",
    "multiple_choice",
    "reorder",
    "count_sequence",
)

BLANK = re.compile(r"_{3,}")


class QuizDraft(AuthoringModel):
    questions: list[Question] = Field(min_length=1, max_length=MAX_QUESTIONS)


class QuizGenerationError(RuntimeError):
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
class QuizGeneration:
    questions: list[Question]
    locale: str
    source_digest: str
    report: ValidationReport
    attempts: int


def generate_quiz(
    *,
    client: LLMClient,
    config: Config,
    line: Line,
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget] = (),
    max_attempts: int | None = None,
) -> QuizGeneration:
    """Generate and validate a quiz draft for one learning locale."""
    if locale not in ("en", "he"):
        raise ValueError(f"unsupported quiz locale: {locale}")

    report = ValidationReport()
    _check_story_approved(episode, report)
    if not report.ok:
        raise QuizGenerationError(
            "the story must be approved before quiz generation",
            report=report,
            locale=locale,
        )

    prompt = render_quiz_prompt(
        config=config,
        line=line,
        episode=episode,
        locale=locale,
        targets=targets,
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
    schema = QuizDraft.model_json_schema()
    user_prompt = prompt
    last_report = ValidationReport()

    for attempt in range(1, attempts_allowed + 1):
        raw = client.generate(
            model=config.models.quiz,
            system=SYSTEM_PROMPT,
            user=user_prompt,
            schema=schema,
            options=options,
        )
        try:
            draft = QuizDraft.model_validate(raw)
        except ValidationError as exc:
            last_report = ValidationReport()
            last_report.extend(validation_error_issues(exc))
            user_prompt = retry_prompt(prompt, last_report)
            continue

        last_report = validate_questions(draft.questions, episode, locale)
        if last_report.ok:
            return QuizGeneration(
                questions=draft.questions,
                locale=locale,
                source_digest=quiz_source_digest(episode, locale),
                report=last_report,
                attempts=attempt,
            )
        user_prompt = retry_prompt(prompt, last_report)

    raise QuizGenerationError(
        f"{locale} quiz failed validation",
        report=last_report,
        locale=locale,
        attempts=attempts_allowed,
    )


def render_quiz_prompt(
    *,
    config: Config,
    line: Line,
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget] = (),
) -> str:
    return render_prompt(
        config,
        QUIZ_PROMPT_NAME,
        build_quiz_prompt_context(line, episode, locale, targets),
    )


def build_quiz_prompt_context(
    line: Line,
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget] = (),
) -> dict[str, object]:
    language_name = "Hebrew" if locale == "he" else "English"
    title = (
        episode.title.he
        if locale == "he" and episode.title.he
        else episode.title.en
    )
    return {
        "line_title": line.locales.en.title or line.quest_line_id,
        "quest_line_id": line.quest_line_id,
        "episode_id": episode.episode_id,
        "episode_title": title or episode.episode_id,
        "language_name": language_name,
        "level": line.level,
        "theme": line.theme or "(none)",
        "locale": locale,
        "pet_token": PET_NAME_TOKEN,
        "min_questions": MIN_QUESTIONS,
        "max_questions": MAX_QUESTIONS,
        "sentences": [
            {
                "key": sentence.key,
                "male": _variant_text(sentence, locale, "male"),
                "female": _variant_text(sentence, locale, "female"),
            }
            for sentence in episode.sentences
        ],
        "targets": [
            {
                "sense_id": target.sense_id,
                "text": target.hebrew if locale == "he" else target.english,
                "sentence_key": next(
                    (
                        pin.sentence_key
                        for pin in episode.targets
                        if pin.sense_id == target.sense_id
                    ),
                    None,
                ),
            }
            for target in targets
        ],
    }


def quiz_source_digest(episode: Episode, locale: str) -> str:
    """Hash the story text and target pins that a quiz was generated from."""
    rows: list[dict[str, Any]] = [
        {
            "key": sentence.key,
            "male": _variant_text(sentence, locale, "male"),
            "female": _variant_text(sentence, locale, "female"),
        }
        for sentence in episode.sentences
    ]
    rows.append(
        {
            "targets": [
                {
                    "sense_id": target.sense_id,
                    "sentence_key": target.sentence_key,
                }
                for target in episode.targets
            ]
        }
    )
    return content_hash(rows)


def validate_quiz(
    episode: Episode,
    locale: str,
    *,
    check_stale: bool = True,
) -> ValidationReport:
    if locale not in ("en", "he"):
        raise ValueError(f"unsupported quiz locale: {locale}")

    quiz = episode.quizzes.he if locale == "he" else episode.quizzes.en
    report = validate_questions(quiz.questions, episode, locale)

    if check_stale:
        status = episode.review.quiz.he if locale == "he" else episode.review.quiz.en
        if status == "stale":
            report.error(
                "quiz_stale",
                "the story changed since the quiz was approved",
                path=f"review.quiz.{locale}",
            )
        metadata = None
        if episode.quiz_generation is not None:
            metadata = (
                episode.quiz_generation.he
                if locale == "he"
                else episode.quiz_generation.en
            )
        if metadata is not None and metadata.source_digest:
            if quiz_source_digest(episode, locale) != metadata.source_digest:
                report.error(
                    "quiz_source_changed",
                    "the story changed since the quiz was generated",
                    path=f"quizzes.{locale}",
                )

    return report


def validate_quizzes(
    episode: Episode,
    locales: Sequence[str] = ("en", "he"),
) -> ValidationReport:
    report = ValidationReport()
    seen: set[tuple[str, str, str | None]] = set()
    for locale in locales:
        for issue in validate_quiz(episode, locale).issues:
            key = (issue.code, issue.message, issue.path)
            if key in seen:
                continue
            seen.add(key)
            report.add(issue)
    return report


def validate_questions(
    questions: Sequence[Question],
    episode: Episode,
    locale: str,
) -> ValidationReport:
    report = ValidationReport()
    if not questions:
        report.error("missing_quiz", "the quiz has no questions", path="questions")
        return report

    keys = {sentence.key: sentence for sentence in episode.sentences}
    present_types = {question.type for question in questions}
    for quiz_type in QUIZ_TYPES:
        if quiz_type not in present_types:
            report.warning(
                "quiz_type_missing",
                f"the quiz has no {quiz_type} question",
                path="questions",
            )

    for index, question in enumerate(questions):
        path = f"questions[{index}]"
        if question.type == "cloze":
            _validate_cloze(question, keys, locale, report, path)
        elif question.type == "multiple_choice":
            _validate_multiple_choice(question, keys, locale, report, path)
        elif question.type == "reorder":
            _validate_reorder(question, keys, locale, report, path)
        elif question.type == "count_sequence":
            _validate_count_sequence(question, locale, report, path)

    return report


def apply_quiz_generation(
    episode: Episode,
    generation: QuizGeneration,
    *,
    config: Config,
    client: LLMClient,
    building_steps: int,
) -> Episode:
    updated = episode.model_copy(deep=True)
    quiz = Quiz(
        questions=generation.questions,
        sentence_building_steps=building_steps,
    )
    if generation.locale == "he":
        updated.quizzes.he = quiz
        updated.review.quiz.he = "generated"
    else:
        updated.quizzes.en = quiz
        updated.review.quiz.en = "generated"

    metadata = GenerationMetadata(
        model=config.models.quiz,
        prompt_version=QUIZ_PROMPT_VERSION,
        generated_at=utc_timestamp(),
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        model_digest=model_digest(client, config.models.quiz),
        source_digest=generation.source_digest,
    )
    current = updated.quiz_generation or EpisodeQuizGeneration()
    if generation.locale == "he":
        current.he = metadata
    else:
        current.en = metadata
    updated.quiz_generation = current
    return updated


def _empty_quiz_generation():
    from questgen.schemas import EpisodeQuizGeneration

    return EpisodeQuizGeneration()


def validate_question_language(
    question: Question,
    locale: str,
    report: ValidationReport,
    path: str,
) -> None:
    for label, text in _language_texts(question):
        stripped = text.replace(PET_NAME_TOKEN, " ")
        text_path = f"{path}.{label}"
        if locale == "en":
            if has_hebrew_letters(stripped):
                report.error(
                    "quiz_english_hebrew_text",
                    "English quiz text contains Hebrew characters",
                    path=text_path,
                )
        else:
            if has_latin_letters(stripped):
                report.error(
                    "quiz_hebrew_latin_text",
                    "Hebrew quiz text contains Latin letters or transliteration",
                    path=text_path,
                )
            if has_parenthetical(stripped):
                report.error(
                    "quiz_hebrew_parenthetical",
                    "Hebrew quiz text contains a parenthetical gloss",
                    path=text_path,
                )


def _validate_cloze(
    question: ClozeQuestion,
    keys: Mapping[str, Any],
    locale: str,
    report: ValidationReport,
    path: str,
) -> None:
    validate_question_language(question, locale, report, path)
    sentence = keys.get(question.sentence_id)
    if sentence is None:
        report.error(
            "quiz_unknown_sentence",
            f"cloze references unknown sentence {question.sentence_id!r}",
            path=f"{path}.sentence_id",
        )
        return

    if isinstance(question.prompt, str):
        prompt_variants = [("prompt", question.prompt)]
    else:
        prompt_variants = [
            ("prompt.male", question.prompt.male),
            ("prompt.female", question.prompt.female),
        ]
    for label, prompt in prompt_variants:
        if not prompt:
            continue
        blanks = BLANK.findall(prompt)
        if len(blanks) != 1:
            report.error(
                "cloze_blank_count",
                "the cloze prompt must contain exactly one blank",
                path=f"{path}.{label}",
            )
    for variant in ("male", "female"):
        source = _variant_text(sentence, locale, variant)
        if source and not _contains_answer(source, question.answer, locale):
            report.error(
                "cloze_answer_not_in_sentence",
                f'the answer "{question.answer}" is missing from the {variant} '
                f"source sentence {question.sentence_id}",
                path=f"{path}.answer",
            )

    if question.accepted_answers and question.answer not in question.accepted_answers:
        report.error(
            "cloze_answer_not_accepted",
            "accepted_answers must include the answer",
            path=f"{path}.accepted_answers",
        )
    if question.options and question.answer not in question.options:
        report.error(
            "cloze_answer_not_in_options",
            "options must include the answer",
            path=f"{path}.options",
        )


def _validate_multiple_choice(
    question: MultipleChoiceQuestion,
    keys: Mapping[str, Any],
    locale: str,
    report: ValidationReport,
    path: str,
) -> None:
    validate_question_language(question, locale, report, path)
    _check_sentence_reference(question.sentence_id, keys, report, path)
    if question.answer not in question.options:
        report.error(
            "multiple_choice_answer_not_in_options",
            "the answer must be one of the options",
            path=f"{path}.answer",
        )
    if len(set(question.options)) != len(question.options):
        report.warning(
            "quiz_duplicate_options",
            "the options contain duplicates",
            path=f"{path}.options",
        )


def _validate_reorder(
    question: ReorderQuestion,
    keys: Mapping[str, Any],
    locale: str,
    report: ValidationReport,
    path: str,
) -> None:
    validate_question_language(question, locale, report, path)
    sentence = _check_sentence_reference(question.sentence_id, keys, report, path)
    expected = list(range(1, len(question.items) + 1))
    if sorted(question.correct_order) != expected:
        report.error(
            "reorder_invalid_order",
            "correct_order must contain 1..N exactly once",
            path=f"{path}.correct_order",
        )
    if sentence is not None:
        source = _variant_text(sentence, locale, "male").casefold()
        for item in question.items:
            if item.casefold() not in source:
                report.warning(
                    "reorder_item_not_in_sentence",
                    f'item "{item}" does not appear in {question.sentence_id}',
                    path=f"{path}.items",
                )


def _validate_count_sequence(
    question: CountSequenceQuestion,
    locale: str,
    report: ValidationReport,
    path: str,
) -> None:
    validate_question_language(question, locale, report, path)
    missing = [item for item in question.answer if item not in question.options]
    if missing:
        report.error(
            "count_answer_not_in_options",
            "count answers must be options: " + ", ".join(missing),
            path=f"{path}.answer",
        )
        return
    positions = [question.options.index(item) for item in question.answer]
    if positions != sorted(positions):
        report.error(
            "count_answer_order",
            "the count answer must follow the option order",
            path=f"{path}.answer",
        )


def _check_sentence_reference(
    sentence_id: str | None,
    keys: Mapping[str, Any],
    report: ValidationReport,
    path: str,
):
    if sentence_id is None:
        return None
    sentence = keys.get(sentence_id)
    if sentence is None:
        report.error(
            "quiz_unknown_sentence",
            f"question references unknown sentence {sentence_id!r}",
            path=f"{path}.sentence_id",
        )
    return sentence


def _check_story_approved(episode: Episode, report: ValidationReport) -> None:
    if episode.review.english != "approved":
        report.error(
            "english_story_not_approved",
            "English must be approved before quiz generation",
            path="review.english",
        )
    if episode.review.hebrew != "approved":
        report.error(
            "hebrew_story_not_approved",
            "Hebrew must be approved before quiz generation",
            path="review.hebrew",
        )


def _variant_text(sentence, locale: str, variant: str) -> str:
    variants = sentence.variants.he if locale == "he" else sentence.variants.en
    if variants is None:
        return ""
    return getattr(variants, variant)


def _contains_answer(text: str, answer: str, locale: str) -> bool:
    if locale == "he":
        return contains_hebrew_target(text, answer)
    return contains_english_target(text, answer)


def _language_texts(question: Question) -> list[tuple[str, str]]:
    texts: list[tuple[str, str]] = []
    prompt = question.prompt
    if isinstance(prompt, str):
        texts.append(("prompt", prompt))
    else:
        if prompt.male:
            texts.append(("prompt.male", prompt.male))
        if prompt.female:
            texts.append(("prompt.female", prompt.female))

    if hasattr(question, "answer"):
        answer = question.answer
        if isinstance(answer, list):
            texts.extend((f"answer[{index}]", item) for index, item in enumerate(answer))
        else:
            texts.append(("answer", answer))
    if hasattr(question, "accepted_answers"):
        texts.extend(
            (f"accepted_answers[{index}]", item)
            for index, item in enumerate(question.accepted_answers)
        )
    if hasattr(question, "options"):
        texts.extend(
            (f"options[{index}]", item)
            for index, item in enumerate(question.options)
        )
    if hasattr(question, "items"):
        texts.extend(
            (f"items[{index}]", item)
            for index, item in enumerate(question.items)
        )
    return [(label, text) for label, text in texts if text]


__all__ = [
    "MAX_BUILDING_STEPS",
    "MAX_QUESTIONS",
    "MIN_QUESTIONS",
    "QUIZ_PROMPT_NAME",
    "QUIZ_PROMPT_VERSION",
    "QUIZ_TYPES",
    "SYSTEM_PROMPT",
    "QuizDraft",
    "QuizGeneration",
    "QuizGenerationError",
    "apply_quiz_generation",
    "build_quiz_prompt_context",
    "generate_quiz",
    "quiz_source_digest",
    "render_quiz_prompt",
    "validate_question_language",
    "validate_questions",
    "validate_quiz",
    "validate_quizzes",
]
