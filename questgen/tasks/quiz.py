"""Per-locale quiz generation and validation.

Questions use the existing runtime shape and stable sentence keys.  Only the
requested learning locale is generated; the other locale's quiz is left
untouched.  Semantic checks go beyond Pydantic: sentence references, cloze
answers inside the source sentence, count-sequence ordering, and locale-only
text.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Collection, Mapping, Sequence

from pydantic import Field, TypeAdapter, ValidationError

from questgen.client import LLMClient, LLMError
from questgen.config import Config
from questgen.hebrew_text import (
    contains_hebrew_target,
    has_hebrew_letters,
    has_latin_letters,
    has_parenthetical,
    hebrew_tokens,
)
from questgen.prompts import render_prompt
from questgen.schemas import (
    PET_NAME_TOKEN,
    AuthoringModel,
    ClozeQuestion,
    CountSequenceQuestion,
    DefinitionQuestion,
    Episode,
    EpisodeQuizGeneration,
    GenderedText,
    GenerationMetadata,
    Line,
    LLMOptions,
    MAX_BUILDING_STEPS,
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
QUIZ_PROMPT_VERSION = "quiz-v3"

SYSTEM_PROMPT = (
    "You write short language-learning quizzes for children. Return only the "
    "JSON object requested by the user. Never add explanations, transliteration, "
    "or glosses."
)

MIN_QUESTIONS = 10
MIN_VALID_QUESTIONS = 8
MAX_QUESTIONS = 12
# The first four types are required; a definition question is added when the
# episode has enough target vocabulary to build one, and is otherwise skipped.
CORE_QUIZ_TYPES = (
    "cloze",
    "multiple_choice",
    "reorder",
    "count_sequence",
)
QUIZ_TYPES = (*CORE_QUIZ_TYPES, "definition")

HEBREW_CLOZE_STOPWORDS = {
    "אז",
    "או",
    "אני",
    "אנחנו",
    "את",
    "אתה",
    "אתם",
    "אתן",
    "ב",
    "גם",
    "הוא",
    "היא",
    "הם",
    "הן",
    "היה",
    "היו",
    "הייתה",
    "הייתי",
    "ו",
    "זה",
    "זו",
    "יש",
    "כל",
    "לא",
    "למה",
    "מן",
    "מאוד",
    "על",
    "עם",
    "פה",
    "של",
    "שם",
}

ENGLISH_CLOZE_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "at",
    "be",
    "but",
    "by",
    "for",
    "from",
    "he",
    "her",
    "his",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "she",
    "that",
    "the",
    "their",
    "then",
    "they",
    "to",
    "very",
    "was",
    "were",
    "with",
}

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


def quiz_model(config: Config, locale: str) -> str:
    """Hebrew quizzes need the Hebrew-capable model; English uses the quiz model."""
    return config.models.hebrew if locale == "he" else config.models.quiz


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
    best_questions: list[Question] = []
    best_report: ValidationReport | None = None
    best_parsed_total = 0

    for attempt in range(1, attempts_allowed + 1):
        raw = client.generate(
            model=quiz_model(config, locale),
            system=SYSTEM_PROMPT,
            user=user_prompt,
            schema=schema,
            options=options,
        )
        questions, parse_report = _parse_questions(raw)
        _repair_cloze_prompts(questions, episode, locale)
        questions = _replace_count_sequence(questions, episode, locale)
        last_report = ValidationReport()
        last_report.extend(parse_report.issues)
        if questions:
            last_report.extend(validate_questions(questions, episode, locale).issues)

        if last_report.ok and _quiz_has_all_types(questions):
            extended, definition_added = _add_definition_question(
                questions, episode, locale, targets
            )
            extended, topped = _top_up_questions(
                extended, episode, locale, targets
            )
            if len(extended) >= MIN_VALID_QUESTIONS:
                if definition_added:
                    last_report.warning(
                        "quiz_definition_added",
                        "added a target-vocabulary meaning question",
                    )
                if topped:
                    last_report.warning(
                        "quiz_questions_topped_up",
                        f"added {topped} story-based question(s) to reach "
                        f"{len(extended)} questions",
                    )
                return QuizGeneration(
                    questions=extended,
                    locale=locale,
                    source_digest=quiz_source_digest(episode, locale),
                    report=last_report,
                    attempts=attempt,
                )

        valid = [
            question
            for question in questions
            if validate_questions([question], episode, locale).ok
        ]
        if len(valid) > len(best_questions):
            best_questions = valid
            best_parsed_total = len(questions)
            best_report = validate_questions(valid, episode, locale)
        user_prompt = retry_prompt(prompt, last_report)

    filled = 0
    if best_questions:
        for question_type in QUIZ_TYPES:
            if any(question.type == question_type for question in best_questions):
                continue
            question = None
            if question_type == "cloze":
                # Build from the story so the blank is never a gendered word.
                question = build_cloze_question(episode, locale, targets)
            elif question_type == "reorder":
                question = build_reorder_question(episode, locale)
            elif question_type == "count_sequence":
                question = build_count_sequence_question(episode, locale)
            elif question_type == "definition":
                question = build_definition_question(episode, locale, targets)
            if question is None:
                question = _generate_focused_question(
                    client=client,
                    config=config,
                    line=line,
                    episode=episode,
                    locale=locale,
                    targets=targets,
                    question_type=question_type,
                    options=options,
                )
            if question is not None:
                best_questions.append(question)
                filled += 1

    topped = 0
    if _quiz_has_all_types(best_questions) and len(best_questions) < MIN_QUESTIONS:
        best_questions, topped = _top_up_questions(
            best_questions, episode, locale, targets
        )

    if best_questions:
        best_report = validate_questions(best_questions, episode, locale)

    if (
        best_report is not None
        and best_report.ok
        and len(best_questions) >= MIN_VALID_QUESTIONS
    ):
        dropped = max(0, best_parsed_total - (len(best_questions) - filled - topped))
        if dropped:
            best_report.warning(
                "quiz_questions_dropped",
                f"kept only the {len(best_questions)} questions that passed "
                f"validation and dropped {dropped} invalid one(s)",
            )
        if filled:
            best_report.warning(
                "quiz_questions_filled",
                f"generated {filled} replacement question(s) for missing types",
            )
        if topped:
            best_report.warning(
                "quiz_questions_topped_up",
                f"added {topped} story-based question(s) to reach "
                f"{len(best_questions)} questions",
            )
        return QuizGeneration(
            questions=best_questions,
            locale=locale,
            source_digest=quiz_source_digest(episode, locale),
            report=best_report,
            attempts=attempts_allowed,
        )

    raise QuizGenerationError(
        f"{locale} quiz failed validation",
        report=last_report,
        locale=locale,
        attempts=attempts_allowed,
    )


def _quiz_has_all_types(questions: Sequence[Question]) -> bool:
    """Check that a draft contains every required question type."""
    types = {question.type for question in questions}
    return all(quiz_type in types for quiz_type in CORE_QUIZ_TYPES)


def _add_definition_question(
    questions: Sequence[Question],
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget],
) -> tuple[list[Question], int]:
    """Append a target-vocabulary meaning question when the draft lacks one."""
    if any(question.type == "definition" for question in questions):
        return list(questions), 0
    question = build_definition_question(episode, locale, targets)
    if question is None:
        return list(questions), 0
    return [*questions, question], 1


def _top_up_questions(
    questions: Sequence[Question],
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget] = (),
) -> tuple[list[Question], int]:
    """Extend a valid but short draft with story-derived questions.

    Some models return only one question per type even when asked for more.
    Cloze and reorder questions can be built directly from story sentences, so
    the quiz reaches the target count without another model call.  Unused
    sentences are preferred, but a sentence may back another question type or
    a different cloze answer.
    """
    result = list(questions)
    added = 0
    while len(result) < MIN_QUESTIONS:
        cloze_pairs = {
            (question.sentence_id, question.answer.casefold())
            for question in result
            if question.type == "cloze"
        }
        cloze_sentences = {
            question.sentence_id
            for question in result
            if question.type == "cloze"
        }
        reorder_sentences = {
            question.sentence_id
            for question in result
            if question.type == "reorder"
        }
        used_sentences = {
            question.sentence_id
            for question in result
            if question.sentence_id is not None
        }
        cloze_count = sum(1 for question in result if question.type == "cloze")
        reorder_count = sum(1 for question in result if question.type == "reorder")

        question: Question | None = None
        if cloze_count <= reorder_count:
            question = build_cloze_question(
                episode,
                locale,
                targets,
                exclude=cloze_pairs,
                exclude_sentences=used_sentences,
            )
            if question is None:
                # Fall back to a sentence used by another question type.
                question = build_cloze_question(
                    episode,
                    locale,
                    targets,
                    exclude=cloze_pairs,
                    exclude_sentences=cloze_sentences,
                )
        if question is None:
            question = build_reorder_question(
                episode, locale, exclude_sentences=used_sentences
            )
            if question is None:
                question = build_reorder_question(
                    episode, locale, exclude_sentences=reorder_sentences
                )
        if question is None:
            question = build_cloze_question(
                episode, locale, targets, exclude=cloze_pairs
            )
        if question is None:
            break
        result.append(question)
        added += 1
    return result, added


def _generate_focused_question(
    *,
    client: LLMClient,
    config: Config,
    line: Line,
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget],
    question_type: str,
    options: dict[str, Any],
    max_attempts: int = 2,
) -> Question | None:
    """Ask for one specific question type when the combined draft is incomplete."""
    base = render_quiz_prompt(
        config=config,
        line=line,
        episode=episode,
        locale=locale,
        targets=targets,
    )
    instruction = (
        f"\n\nReturn exactly one {question_type} question and nothing else. "
        'Use the JSON object {"questions": [one question]}.'
    )
    user = base + instruction
    for _ in range(max(1, max_attempts)):
        try:
            raw = client.generate(
                model=quiz_model(config, locale),
                system=SYSTEM_PROMPT,
                user=user,
                schema=None,
                options=options,
            )
        except LLMError as exc:
            report = ValidationReport()
            report.error("llm_error", str(exc))
            user = retry_prompt(base + instruction, report)
            continue
        questions, parse_report = _parse_questions(raw)
        _repair_cloze_prompts(questions, episode, locale)
        report = ValidationReport()
        report.extend(parse_report.issues)
        for question in questions:
            if question.type != question_type:
                continue
            question_report = validate_questions([question], episode, locale)
            report.extend(question_report.issues)
            if question_report.ok:
                return question
        user = retry_prompt(base + instruction, report)
    return None


def _parse_questions(raw: Mapping[str, Any]) -> tuple[list[Question], ValidationReport]:
    """Parse each question on its own so one malformed item does not sink the quiz."""
    report = ValidationReport()
    if isinstance(raw, Mapping) and isinstance(raw.get("type"), str):
        items: object = [raw]
    else:
        items = raw.get("questions") if isinstance(raw, Mapping) else None
    if not isinstance(items, list) or not items:
        report.error("missing_quiz", "the quiz has no questions", path="questions")
        return [], report

    adapter = TypeAdapter(Question)
    questions: list[Question] = []
    for index, item in enumerate(items):
        try:
            questions.append(adapter.validate_python(item))
        except ValidationError as exc:
            report.extend(
                validation_error_issues(exc, prefix=f"questions[{index}]")
            )
    return questions, report


def _repair_cloze_prompts(
    questions: Sequence[Question],
    episode: Episode,
    locale: str,
) -> None:
    """Rebuild cloze prompts from the story sentence so they cannot drift.

    The model only has to choose the sentence and the answer.  When the answer
    appears as a whole word in both gender variants, the prompt is regenerated
    from the source; otherwise the original prompt is left for validation and
    the question may be dropped.
    """
    sentences = {sentence.key: sentence for sentence in episode.sentences}
    for question in questions:
        if question.type != "cloze":
            continue
        if question.answer not in question.accepted_answers:
            question.accepted_answers = [
                question.answer,
                *question.accepted_answers,
            ]
        if question.answer not in question.options:
            question.options = [question.answer, *question.options]
        sentence = sentences.get(question.sentence_id)
        if sentence is None:
            continue
        male = _blank_out_word(
            _variant_text(sentence, locale, "male"), question.answer, locale
        )
        female = _blank_out_word(
            _variant_text(sentence, locale, "female"), question.answer, locale
        )
        if male and female:
            question.prompt = GenderedText(male=male, female=female)


def _replace_count_sequence(
    questions: Sequence[Question],
    episode: Episode,
    locale: str,
) -> list[Question]:
    """Replace the model's count question with a verified story-order one.

    A count question is only correct when its answer follows the story, which
    cannot be checked from short step phrases.  Building it from the sentences
    keeps the answer right every time.
    """
    replacement = build_count_sequence_question(episode, locale)
    if replacement is None:
        return list(questions)
    kept = [question for question in questions if question.type != "count_sequence"]
    return [*kept, replacement]


def _blank_out_word(source: str, answer: str, locale: str) -> str | None:
    if not source or not answer:
        return None
    if locale == "he":
        pattern = re.compile(
            rf"(?<![\u0590-\u05FF]){re.escape(answer)}(?![\u0590-\u05FF])"
        )
    else:
        pattern = re.compile(
            rf"(?<![A-Za-z_]){re.escape(answer)}(?![A-Za-z_])",
            re.IGNORECASE,
        )
    repaired, count = pattern.subn("____", source, count=1)
    return repaired if count == 1 else None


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
        "other_language_name": "English" if locale == "he" else "Hebrew",
        "level": line.level,
        "theme": line.theme or "(none)",
        "locale": locale,
        "pet_token": PET_NAME_TOKEN,
        "reorder_prompt": (
            "שימו את המילים לפי הסדר." if locale == "he" else "Put the words in order."
        ),
        "count_sequence_prompt": (
            "בחרו את הסדר הנכון." if locale == "he" else "Choose the correct order."
        ),
        "min_questions": MIN_QUESTIONS,
        "max_questions": MAX_QUESTIONS,
        "cloze_words": cloze_candidates(episode, locale),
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
                "part_of_speech": target.part_of_speech,
                "gloss": target.gloss,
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


def cloze_candidates(episode: Episode, locale: str) -> list[dict[str, object]]:
    """List words that are unchanged between the male and female variants."""
    candidates: list[dict[str, object]] = []
    stopwords = (
        HEBREW_CLOZE_STOPWORDS if locale == "he" else ENGLISH_CLOZE_STOPWORDS
    )
    minimum = 2 if locale == "he" else 3
    for sentence in episode.sentences:
        male = _cloze_words(_variant_text(sentence, locale, "male"), locale)
        female = {
            word.casefold()
            for word in _cloze_words(_variant_text(sentence, locale, "female"), locale)
        }
        words: list[str] = []
        seen: set[str] = set()
        for word in male:
            key = word.casefold()
            if key in seen or key not in female:
                continue
            if key in stopwords or len(word) < minimum:
                continue
            seen.add(key)
            words.append(word)
        if words:
            candidates.append({"key": sentence.key, "words": words[:4]})
    return candidates


def build_reorder_question(
    episode: Episode,
    locale: str,
    *,
    exclude_sentences: Collection[str] = (),
) -> ReorderQuestion | None:
    """Build a sentence-ordering question straight from a story sentence."""
    prompt = (
        "שימו את המילים לפי הסדר."
        if locale == "he"
        else "Put the words in order."
    )
    skipped = set(exclude_sentences)
    for sentence in episode.sentences:
        if sentence.key in skipped:
            continue
        words = _reorder_items(_variant_text(sentence, locale, "male"))[:6]
        if len(words) < 3:
            continue
        items = list(reversed(words))
        correct_order = list(range(len(items), 0, -1))
        return ReorderQuestion(
            type="reorder",
            sentence_id=sentence.key,
            prompt=prompt,
            items=items,
            correct_order=correct_order,
        )
    return None


def _reorder_items(text: str) -> list[str]:
    """Split a sentence into whole words without punctuation."""
    normalized = text.replace(PET_NAME_TOKEN, " petname ")
    normalized = re.sub(r"[.,;:!?\"'()\[\]{}׳״]", " ", normalized)
    items: list[str] = []
    for raw in normalized.split():
        items.append(PET_NAME_TOKEN if raw.casefold() == "petname" else raw)
    return items


def build_count_sequence_question(
    episode: Episode,
    locale: str,
) -> CountSequenceQuestion | None:
    """Order the episode sentences so the count question is always correct."""
    steps = [
        _variant_text(sentence, locale, "male").strip()
        for sentence in episode.sentences
    ]
    steps = [step for step in steps if step][:4]
    if len(steps) < 3:
        return None
    options = [steps]
    for candidate in (steps[1:] + steps[:1], list(reversed(steps))):
        if candidate not in options:
            options.append(candidate)
    if len(options) < 2:
        return None
    return CountSequenceQuestion(
        type="count_sequence",
        prompt=(
            "בחרו את הסדר הנכון."
            if locale == "he"
            else "Choose the correct order."
        ),
        options=options,
        answer=steps,
    )


def build_definition_question(
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget] = (),
) -> DefinitionQuestion | None:
    """Build a word-meaning question from the episode's target vocabulary.

    The prompt is in the quiz language and contains the target word.  The
    options are short meanings in the other language, so a Hebrew quiz asks
    about a Hebrew word and offers English meanings (and the reverse for an
    English quiz).  Distractors prefer words with the same part of speech.
    """
    if locale not in ("en", "he"):
        return None

    entries: list[tuple[VocabularyTarget, str, str]] = []
    for target in targets:
        learning = target.hebrew if locale == "he" else target.english
        if locale == "he":
            meaning = target.gloss or target.english
        else:
            meaning = target.hebrew
        if not learning or not meaning:
            continue
        entries.append((target, learning.strip(), meaning.strip()))
    if len(entries) < 2:
        return None

    pins = {
        pin.sense_id: pin.sentence_key
        for pin in episode.targets
        if pin.sentence_key
    }
    for target, learning, meaning in entries:
        distractors: list[tuple[int, str]] = []
        seen = {meaning.casefold()}
        for other, _, other_meaning in entries:
            if other.sense_id == target.sense_id:
                continue
            key = other_meaning.casefold()
            if key in seen:
                continue
            seen.add(key)
            same_pos = bool(
                target.part_of_speech
                and other.part_of_speech
                and target.part_of_speech == other.part_of_speech
            )
            distractors.append((0 if same_pos else 1, other_meaning))
        distractors.sort(key=lambda item: item[0])
        options = [meaning, *(value for _, value in distractors)]
        if len(options) < 2:
            continue
        prompt = (
            f'איזו מילה פירושה "{learning}"?'
            if locale == "he"
            else f'Which word means "{learning}"?'
        )
        return DefinitionQuestion(
            type="definition",
            sentence_id=pins.get(target.sense_id),
            prompt=prompt,
            options=options[:4],
            answer=meaning,
        )
    return None


def _cloze_words(text: str, locale: str) -> list[str]:
    stripped = text.replace(PET_NAME_TOKEN, " ")
    if locale == "he":
        return re.findall(r"[\u0590-\u05FF]+", stripped)
    return re.findall(r"[A-Za-z']+", stripped)


def build_cloze_question(
    episode: Episode,
    locale: str,
    targets: Sequence[VocabularyTarget] = (),
    *,
    exclude: Collection[tuple[str, str]] = (),
    exclude_sentences: Collection[str] = (),
) -> ClozeQuestion | None:
    """Build a cloze from the story without asking the model for one.

    Words are taken from :func:`cloze_candidates`, so the answer is identical in
    the male and female variants.  Distractors come from other story words and
    the target vocabulary in the same locale.
    """
    excluded = {
        (str(sentence_id), str(answer).casefold())
        for sentence_id, answer in exclude
    }
    skipped = set(exclude_sentences)
    sentences = {sentence.key: sentence for sentence in episode.sentences}
    candidates = cloze_candidates(episode, locale)
    pool: list[str] = []
    for entry in candidates:
        for word in entry["words"]:
            if word.casefold() not in {existing.casefold() for existing in pool}:
                pool.append(word)
    for target in targets:
        text = target.hebrew if locale == "he" else target.english
        if text and text.casefold() not in {existing.casefold() for existing in pool}:
            pool.append(text)

    for entry in candidates:
        sentence = sentences.get(str(entry["key"]))
        if sentence is None or sentence.key in skipped:
            continue
        for answer in entry["words"]:
            if (sentence.key, answer.casefold()) in excluded:
                continue
            male = _blank_out_word(
                _variant_text(sentence, locale, "male"), answer, locale
            )
            female = _blank_out_word(
                _variant_text(sentence, locale, "female"), answer, locale
            )
            if not male or not female:
                continue
            distractors = [
                word
                for word in pool
                if word.casefold() != answer.casefold()
            ][:3]
            if not distractors:
                continue
            return ClozeQuestion(
                type="cloze",
                sentence_id=sentence.key,
                prompt=GenderedText(male=male, female=female),
                answer=answer,
                accepted_answers=[answer],
                options=[answer, *distractors],
            )
    return None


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
    # Definition questions are optional; the four core types are required.
    for quiz_type in CORE_QUIZ_TYPES:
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
        elif question.type == "definition":
            _validate_definition(question, keys, locale, report, path)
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

    model = quiz_model(config, generation.locale)
    metadata = GenerationMetadata(
        model=model,
        prompt_version=QUIZ_PROMPT_VERSION,
        generated_at=utc_timestamp(),
        temperature=config.generation.temperature,
        seed=config.generation.seed,
        model_digest=model_digest(client, model),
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
        prompt = dict(prompt_variants).get(f"prompt.{variant}")
        if prompt and PET_NAME_TOKEN in source and PET_NAME_TOKEN not in prompt:
            report.error(
                "cloze_prompt_missing_pet_token",
                "keep the literal {{pet_name}} token from the story sentence",
                path=f"{path}.prompt.{variant}",
            )
        if prompt and len(BLANK.findall(prompt)) == 1 and source:
            if not _cloze_prompt_matches(prompt, source, question.answer):
                report.error(
                    "cloze_prompt_not_source_sentence",
                    f"the {variant} cloze prompt must be the source sentence with "
                    "one word replaced by the answer and a blank",
                    path=f"{path}.prompt.{variant}",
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


def _validate_definition(
    question: DefinitionQuestion,
    keys: Mapping[str, Any],
    locale: str,
    report: ValidationReport,
    path: str,
) -> None:
    """Check that the prompt is in the quiz language and meanings are not.

    A definition question is deliberately bilingual: the target word stays in
    the learning language while its meanings are written in the other language.
    """
    _check_sentence_reference(question.sentence_id, keys, report, path)
    if isinstance(question.prompt, str):
        prompts = [("prompt", question.prompt)]
    else:
        prompts = [
            ("prompt.male", question.prompt.male),
            ("prompt.female", question.prompt.female),
        ]
    for label, text in prompts:
        stripped = text.replace(PET_NAME_TOKEN, " ")
        if locale == "en":
            if has_hebrew_letters(stripped):
                report.error(
                    "quiz_english_hebrew_text",
                    "English quiz text contains Hebrew characters",
                    path=f"{path}.{label}",
                )
        else:
            if has_latin_letters(stripped):
                report.error(
                    "quiz_hebrew_latin_text",
                    "Hebrew quiz text contains Latin letters or transliteration",
                    path=f"{path}.{label}",
                )
            if has_parenthetical(stripped):
                report.error(
                    "quiz_hebrew_parenthetical",
                    "Hebrew quiz text contains a parenthetical gloss",
                    path=f"{path}.{label}",
                )

    meaning_texts = [("answer", question.answer)]
    meaning_texts.extend(
        (f"options[{index}]", option)
        for index, option in enumerate(question.options)
    )
    for label, text in meaning_texts:
        if locale == "en":
            if has_latin_letters(text):
                report.error(
                    "definition_options_not_hebrew",
                    "English-quiz definition options must be in Hebrew",
                    path=f"{path}.{label}",
                )
        else:
            if has_hebrew_letters(text):
                report.error(
                    "definition_options_not_english",
                    "Hebrew-quiz definition options must be in English",
                    path=f"{path}.{label}",
                )

    if question.answer not in question.options:
        report.error(
            "definition_answer_not_in_options",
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
    if question.sentence_id is None:
        report.error(
            "reorder_missing_sentence",
            "reorder must reference a story sentence",
            path=f"{path}.sentence_id",
        )
    sentence = _check_sentence_reference(question.sentence_id, keys, report, path)
    expected = list(range(1, len(question.items) + 1))
    if sorted(question.correct_order) != expected:
        report.error(
            "reorder_invalid_order",
            "correct_order must contain 1..N exactly once",
            path=f"{path}.correct_order",
        )
    if sentence is not None:
        sources = [
            _reorder_tokens(_variant_text(sentence, locale, variant))
            for variant in ("male", "female")
        ]
        for item in question.items:
            item_tokens = _reorder_tokens(item)
            if not any(_is_subsequence(item_tokens, source) for source in sources if source):
                report.warning(
                    "reorder_item_not_in_sentence",
                    f'item "{item}" does not appear in {question.sentence_id}',
                    path=f"{path}.items",
                )
        if sorted(question.correct_order) == expected:
            ordered_tokens = [
                token
                for position in question.correct_order
                for token in _reorder_tokens(question.items[position - 1])
            ]
            if ordered_tokens and not any(
                _is_subsequence(ordered_tokens, source)
                for source in sources
                if source
            ):
                report.error(
                    "reorder_not_source_sentence",
                    "the ordered words must follow the story sentence",
                    path=f"{path}.items",
                )


def _reorder_tokens(text: str) -> list[str]:
    """Split text into comparable words while keeping the pet placeholder."""
    normalized = text.replace(PET_NAME_TOKEN, " petname ")
    normalized = re.sub(r"[.,;:!?\"'()\[\]{}׳״]", " ", normalized)
    return [token.casefold() for token in normalized.split() if token]


def _is_subsequence(needle: Sequence[str], haystack: Sequence[str]) -> bool:
    """Return True when every needle token appears in order in the haystack."""
    if not needle:
        return False
    remaining = iter(haystack)
    return all(token in remaining for token in needle)


def _validate_count_sequence(
    question: CountSequenceQuestion,
    locale: str,
    report: ValidationReport,
    path: str,
) -> None:
    validate_question_language(question, locale, report, path)
    if question.answer not in question.options:
        report.error(
            "count_answer_not_in_options",
            "the answer must match one of the ordered options exactly",
            path=f"{path}.answer",
        )
    unique_options = {tuple(option) for option in question.options}
    if len(unique_options) != len(question.options):
        report.error(
            "count_duplicate_options",
            "every ordered option must be different",
            path=f"{path}.options",
        )
    if len(unique_options) < 2:
        report.error(
            "count_not_enough_options",
            "the question needs at least two different ordered options",
            path=f"{path}.options",
        )
    expected_steps = Counter(question.answer)
    if any(Counter(option) != expected_steps for option in question.options):
        report.error(
            "count_options_not_permutations",
            "every option must reorder the same steps as the answer",
            path=f"{path}.options",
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


def _cloze_prompt_matches(prompt: str, source: str, answer: str) -> bool:
    """The prompt with the blank filled must reproduce the source sentence."""
    filled = BLANK.sub(lambda match: answer, prompt, count=1)
    return _normalized_sentence(filled) == _normalized_sentence(source)


def _normalized_sentence(text: str) -> str:
    text = " ".join(text.split())
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    return text.casefold()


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
        for index, option in enumerate(question.options):
            if isinstance(option, list):
                texts.extend(
                    (f"options[{index}][{position}]", item)
                    for position, item in enumerate(option)
                )
            else:
                texts.append((f"options[{index}]", option))
    if hasattr(question, "items"):
        texts.extend(
            (f"items[{index}]", item)
            for index, item in enumerate(question.items)
        )
    return [(label, text) for label, text in texts if text]


__all__ = [
    "CORE_QUIZ_TYPES",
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
    "build_cloze_question",
    "build_count_sequence_question",
    "build_definition_question",
    "build_quiz_prompt_context",
    "build_reorder_question",
    "generate_quiz",
    "quiz_model",
    "quiz_source_digest",
    "render_quiz_prompt",
    "validate_question_language",
    "validate_questions",
    "validate_quiz",
    "validate_quizzes",
]
