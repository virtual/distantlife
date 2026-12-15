"""Pydantic models for quest authoring content.

The authoring tree under ``content/`` is the source of truth for quest lines.
These models define the JSON contract for ``line.json`` and the per-episode
files.  They are intentionally strict: unknown fields are rejected so a typo in
an authoring file fails loudly instead of silently disappearing.

Published runtime JSON is a different, smaller shape assembled by the publish
pipeline; the models here are authoring-only.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "1.0.0"
MAX_BUILDING_STEPS = 10

Gender = Literal["male", "female"]
Locale = Literal["en", "he"]

EnglishStatus = Literal["draft", "generated", "reviewed", "approved"]
HebrewStatus = Literal["not_started", "generated", "reviewed", "approved", "stale"]
QuizStatus = Literal["missing", "generated", "reviewed", "approved", "stale"]
SummaryStatus = Literal["missing", "generated", "approved", "stale"]
PublishStatus = Literal["draft", "published", "archived"]
CharacterRole = Literal["pet", "supporting"]

DASH_CASE_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
SENTENCE_KEY_PATTERN = r"^s[1-9][0-9]*$"
PET_NAME_TOKEN = "{{pet_name}}"

NonEmptyText = Annotated[str, Field(min_length=1)]


class AuthoringModel(BaseModel):
    """Base class for authoring models."""

    model_config = ConfigDict(extra="forbid")


class LLMOptions(BaseModel):
    """Options passed to the model server for one completion."""

    model_config = ConfigDict(extra="forbid")

    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    seed: int = 42
    num_ctx: int = Field(default=8192, gt=0)

    def to_ollama_options(self) -> dict[str, object]:
        return {
            "temperature": self.temperature,
            "seed": self.seed,
            "num_ctx": self.num_ctx,
        }


class GenderedText(AuthoringModel):
    """A sentence or prompt rendered for the pet's grammatical gender."""

    male: str = ""
    female: str = ""


class SentenceVariants(AuthoringModel):
    en: GenderedText
    he: GenderedText | None = None


class Sentence(AuthoringModel):
    key: str = Field(pattern=SENTENCE_KEY_PATTERN)
    variants: SentenceVariants
    hebrew_stale: bool = False


class Target(AuthoringModel):
    sense_id: int = Field(gt=0)
    sentence_key: str | None = Field(default=None, pattern=SENTENCE_KEY_PATTERN)


class Character(AuthoringModel):
    name: NonEmptyText
    role: CharacterRole
    gender: Gender | None = None


class LocalizedTitle(AuthoringModel):
    en: str = ""
    he: str = ""


class LocalizedLineText(AuthoringModel):
    title: str = ""
    summary: str = ""


class LineLocales(AuthoringModel):
    en: LocalizedLineText = Field(default_factory=LocalizedLineText)
    he: LocalizedLineText = Field(default_factory=LocalizedLineText)


class LineReview(AuthoringModel):
    summary: SummaryStatus = "missing"
    publish: PublishStatus = "draft"


class QuizReview(AuthoringModel):
    en: QuizStatus = "missing"
    he: QuizStatus = "missing"


class EpisodeReview(AuthoringModel):
    english: EnglishStatus = "draft"
    hebrew: HebrewStatus = "not_started"
    quiz: QuizReview = Field(default_factory=QuizReview)


class GenerationMetadata(AuthoringModel):
    model: str = ""
    prompt_version: str = ""
    generated_at: str = ""
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    seed: int | None = None
    model_digest: str | None = None
    source_digest: str | None = None


class LineSummaryGeneration(AuthoringModel):
    en: GenerationMetadata | None = None
    he: GenerationMetadata | None = None


class EpisodeQuizGeneration(AuthoringModel):
    en: GenerationMetadata | None = None
    he: GenerationMetadata | None = None


class Line(AuthoringModel):
    schema_version: Literal["1.0.0"] = SCHEMA_VERSION
    quest_line_id: str = Field(pattern=DASH_CASE_PATTERN)
    pet_type_id: int = Field(gt=0)
    theme: str = ""
    level: str = "A2"
    unlock_cost: int = Field(default=0, ge=0)
    pass_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    episode_order: list[str] = Field(min_length=1)
    locales: LineLocales = Field(default_factory=LineLocales)
    review: LineReview = Field(default_factory=LineReview)
    generation: GenerationMetadata | None = None
    summary_generation: LineSummaryGeneration | None = None

    @model_validator(mode="after")
    def _episode_order_is_unique(self) -> Line:
        if len(set(self.episode_order)) != len(self.episode_order):
            raise ValueError("episode_order must not contain duplicate episode ids")
        return self


Prompt = str | GenderedText


class ClozeQuestion(AuthoringModel):
    type: Literal["cloze"]
    sentence_id: str = Field(pattern=SENTENCE_KEY_PATTERN)
    prompt: Prompt
    answer: NonEmptyText
    accepted_answers: list[str] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)


class MultipleChoiceQuestion(AuthoringModel):
    type: Literal["multiple_choice"]
    sentence_id: str | None = Field(default=None, pattern=SENTENCE_KEY_PATTERN)
    prompt: Prompt
    options: list[str] = Field(min_length=2)
    answer: NonEmptyText

    @model_validator(mode="after")
    def _answer_is_an_option(self) -> MultipleChoiceQuestion:
        if self.answer not in self.options:
            raise ValueError("answer must be one of the provided options")
        return self


class DefinitionQuestion(AuthoringModel):
    """A target-language word with its meaning in the other language.

    The prompt stays in the quiz locale; the options and answer are written in
    the other language so the learner has to recognise the meaning.
    """

    type: Literal["definition"]
    sentence_id: str | None = Field(default=None, pattern=SENTENCE_KEY_PATTERN)
    prompt: Prompt
    options: list[str] = Field(min_length=2)
    answer: NonEmptyText

    @model_validator(mode="after")
    def _answer_is_an_option(self) -> DefinitionQuestion:
        if self.answer not in self.options:
            raise ValueError("answer must be one of the provided options")
        return self


class ReorderQuestion(AuthoringModel):
    type: Literal["reorder"]
    sentence_id: str | None = Field(default=None, pattern=SENTENCE_KEY_PATTERN)
    prompt: Prompt
    items: list[str] = Field(min_length=2)
    correct_order: list[int]

    @model_validator(mode="after")
    def _correct_order_is_complete(self) -> ReorderQuestion:
        expected = list(range(1, len(self.items) + 1))
        if sorted(self.correct_order) != expected:
            raise ValueError("correct_order must contain 1..N exactly once")
        return self


class CountSequenceQuestion(AuthoringModel):
    type: Literal["count_sequence"]
    sentence_id: str | None = Field(default=None, pattern=SENTENCE_KEY_PATTERN)
    prompt: Prompt
    options: list[list[str]] = Field(min_length=2)
    answer: list[str] = Field(min_length=2)


Question = Annotated[
    ClozeQuestion
    | MultipleChoiceQuestion
    | DefinitionQuestion
    | ReorderQuestion
    | CountSequenceQuestion,
    Field(discriminator="type"),
]


class Quiz(AuthoringModel):
    questions: list[Question] = Field(default_factory=list)
    sentence_building_steps: int = Field(
        default=0, ge=0, le=MAX_BUILDING_STEPS
    )


class EpisodeQuizzes(AuthoringModel):
    en: Quiz = Field(default_factory=Quiz)
    he: Quiz = Field(default_factory=Quiz)


class Episode(AuthoringModel):
    schema_version: Literal["1.0.0"] = SCHEMA_VERSION
    episode_id: str = Field(pattern=DASH_CASE_PATTERN)
    title: LocalizedTitle = Field(default_factory=LocalizedTitle)
    storyline_en: str = ""
    pass_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    characters: list[Character] = Field(default_factory=list)
    targets: list[Target] = Field(default_factory=list)
    sentences: list[Sentence] = Field(default_factory=list)
    quizzes: EpisodeQuizzes = Field(default_factory=EpisodeQuizzes)
    review: EpisodeReview = Field(default_factory=EpisodeReview)
    generation: GenerationMetadata | None = None
    hebrew_generation: GenerationMetadata | None = None
    quiz_generation: EpisodeQuizGeneration | None = None


def authoring_json_schemas() -> dict[str, dict[str, object]]:
    """Return JSON Schemas for the two authoring document types."""
    return {
        "line": Line.model_json_schema(),
        "episode": Episode.model_json_schema(),
    }


__all__ = [
    "DASH_CASE_PATTERN",
    "PET_NAME_TOKEN",
    "SCHEMA_VERSION",
    "SENTENCE_KEY_PATTERN",
    "Character",
    "CharacterRole",
    "ClozeQuestion",
    "CountSequenceQuestion",
    "EnglishStatus",
    "Episode",
    "EpisodeQuizGeneration",
    "EpisodeQuizzes",
    "EpisodeReview",
    "Gender",
    "GenderedText",
    "GenerationMetadata",
    "HebrewStatus",
    "Line",
    "LineLocales",
    "LineReview",
    "LineSummaryGeneration",
    "LLMOptions",
    "Locale",
    "LocalizedLineText",
    "LocalizedTitle",
    "MultipleChoiceQuestion",
    "PublishStatus",
    "Question",
    "Quiz",
    "QuizReview",
    "QuizStatus",
    "ReorderQuestion",
    "Sentence",
    "SentenceVariants",
    "SummaryStatus",
    "Target",
    "authoring_json_schemas",
]
