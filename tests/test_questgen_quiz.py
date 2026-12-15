from __future__ import annotations

import tempfile
import unittest
from unittest import mock
from pathlib import Path

from pydantic import ValidationError

from questgen.config import load_config
from questgen.content import load_bundle
from questgen.hebrew_text import has_hebrew_letters, has_latin_letters
from questgen.schemas import (
    PET_NAME_TOKEN,
    ClozeQuestion,
    CountSequenceQuestion,
    DefinitionQuestion,
    GenderedText,
    MultipleChoiceQuestion,
    ReorderQuestion,
)
from questgen.tasks.quiz import (
    QuizDraft,
    QuizGenerationError,
    apply_quiz_generation,
    build_cloze_question,
    build_count_sequence_question,
    build_definition_question,
    build_quiz_prompt_context,
    build_reorder_question,
    generate_quiz,
    render_quiz_prompt,
    validate_question_language,
    validate_questions,
    validate_quiz,
)
from questgen.testing import FakeLLMClient
from questgen.validate import ValidationReport
from questgen.vocabulary import VocabularyTarget

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_LINE = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "questgen"
    / "content"
    / "quest-lines"
    / "garden-adventure"
)
GOLDEN_PROMPT = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "questgen"
    / "prompts"
    / "quiz_generate_golden.txt"
)

TARGETS = [
    VocabularyTarget(136, "hunger", "רעב", "published", None),
    VocabularyTarget(140, "garden", "גן", "published", "garden"),
]

EN_QUESTIONS = [
    {
        "type": "cloze",
        "sentence_id": "s3",
        "prompt": {
            "male": "He put the ____ in the dirt.",
            "female": "She put the ____ in the dirt.",
        },
        "answer": "seed",
        "accepted_answers": ["seed", "seeds"],
        "options": ["seed", "basket", "garden"],
    },
    {
        "type": "multiple_choice",
        "sentence_id": "s2",
        "prompt": "What did he take to the garden?",
        "options": ["a basket", "a seed", "a carrot"],
        "answer": "a basket",
    },
    {
        "type": "reorder",
        "sentence_id": "s2",
        "prompt": "Put the words in order.",
        "items": ["He", "took", "a", "basket"],
        "correct_order": [1, 2, 3, 4],
    },
    {
        "type": "count_sequence",
        "prompt": "Choose the correct order.",
        "options": [
            ["one", "two", "three", "four"],
            ["two", "one", "three", "four"],
            ["four", "three", "two", "one"],
        ],
        "answer": ["one", "two", "three", "four"],
    },
]

HE_QUESTIONS = [
    {
        "type": "cloze",
        "sentence_id": "s3",
        "prompt": {
            "male": "הוא שם את ____ באדמה.",
            "female": "היא שמה את ____ באדמה.",
        },
        "answer": "הזרע",
        "accepted_answers": ["הזרע"],
        "options": ["הזרע", "הסל", "הגן"],
    },
    {
        "type": "multiple_choice",
        "sentence_id": "s2",
        "prompt": "מה הוא לקח לגן?",
        "options": ["סל", "זרע", "גזר"],
        "answer": "סל",
    },
    {
        "type": "reorder",
        "sentence_id": "s2",
        "prompt": "שימו את המילים לפי הסדר.",
        "items": ["הוא", "לקח", "סל", "לגן"],
        "correct_order": [1, 2, 3, 4],
    },
    {
        "type": "count_sequence",
        "prompt": "בחרו את הסדר הנכון.",
        "options": [
            ["אחד", "שתיים", "שלושה"],
            ["שתיים", "אחד", "שלושה"],
            ["שלושה", "שתיים", "אחד"],
        ],
        "answer": ["אחד", "שתיים", "שלושה"],
    },
]


def make_config(root: Path):
    return load_config(
        root=root,
        environ={"QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts")},
    )


def draft(questions):
    return {"questions": questions}


class QuizValidationTestCase(unittest.TestCase):
    def setUp(self):
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def test_fixture_quizzes_validate(self):
        self.assertTrue(validate_quiz(self.episode, "en").ok)
        self.assertTrue(validate_quiz(self.episode, "he").ok)

    def test_all_question_types_pass(self):
        questions = QuizDraft.model_validate(draft(EN_QUESTIONS)).questions

        report = validate_questions(questions, self.episode, "en")

        self.assertTrue(report.ok, [issue.message for issue in report.errors])

    def test_unknown_sentence_key_is_an_error(self):
        question = MultipleChoiceQuestion(
            type="multiple_choice",
            sentence_id="s9",
            prompt="What happened?",
            options=["a", "b"],
            answer="a",
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn("quiz_unknown_sentence", {issue.code for issue in report.errors})

    def test_cloze_answer_must_be_in_the_source_sentence(self):
        question = ClozeQuestion(
            type="cloze",
            sentence_id="s3",
            prompt=GenderedText(
                male="He put the ____ in the dirt.",
                female="She put the ____ in the dirt.",
            ),
            answer="basket",
            accepted_answers=["basket"],
            options=["basket"],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn(
            "cloze_answer_not_in_sentence",
            {issue.code for issue in report.errors},
        )

    def test_cloze_prompt_requires_exactly_one_blank(self):
        question = ClozeQuestion(
            type="cloze",
            sentence_id="s3",
            prompt=GenderedText(
                male="He put the seed in the dirt.",
                female="She put the seed in the dirt.",
            ),
            answer="seed",
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn("cloze_blank_count", {issue.code for issue in report.errors})

    def test_cloze_options_must_include_the_answer(self):
        question = ClozeQuestion(
            type="cloze",
            sentence_id="s3",
            prompt=GenderedText(
                male="He put the ____ in the dirt.",
                female="She put the ____ in the dirt.",
            ),
            answer="seed",
            options=["basket", "garden"],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn(
            "cloze_answer_not_in_options",
            {issue.code for issue in report.errors},
        )

    def test_count_answer_must_be_an_option(self):
        question = CountSequenceQuestion(
            type="count_sequence",
            prompt="Choose the correct order.",
            options=[["one", "two"], ["two", "one"]],
            answer=["one", "three"],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn(
            "count_answer_not_in_options",
            {issue.code for issue in report.errors},
        )

    def test_count_answer_must_match_an_ordered_option(self):
        question = CountSequenceQuestion(
            type="count_sequence",
            prompt="Choose the correct order.",
            options=[["two", "one"], ["one", "three"]],
            answer=["one", "two"],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn(
            "count_answer_not_in_options",
            {issue.code for issue in report.errors},
        )

    def test_definition_question_accepts_meanings_in_the_other_language(self):
        english_quiz = DefinitionQuestion(
            type="definition",
            prompt='Which word means "seed"?',
            options=["זרע", "סל", "גן"],
            answer="זרע",
        )
        hebrew_quiz = DefinitionQuestion(
            type="definition",
            prompt='איזו מילה פירושה "זרע"?',
            options=["seed", "basket", "garden"],
            answer="seed",
        )

        self.assertTrue(validate_questions([english_quiz], self.episode, "en").ok)
        self.assertTrue(validate_questions([hebrew_quiz], self.episode, "he").ok)

    def test_definition_options_must_use_the_other_language(self):
        hebrew_quiz = DefinitionQuestion(
            type="definition",
            prompt='איזו מילה פירושה "זרע"?',
            options=["זרע", "סל", "גן"],
            answer="זרע",
        )

        report = validate_questions([hebrew_quiz], self.episode, "he")

        self.assertIn(
            "definition_options_not_english",
            {issue.code for issue in report.errors},
        )

    def test_cloze_prompt_must_match_source_sentence_variants(self):
        question = ClozeQuestion(
            type="cloze",
            sentence_id="s1",
            prompt=GenderedText(
                male="הוא היה ____ מאוד.",
                female="היא הייתה ____ מאוד.",
            ),
            answer="רעב",
            accepted_answers=["רעב"],
            options=["רעב"],
        )

        report = validate_questions([question], self.episode, "he")

        self.assertIn(
            "cloze_prompt_not_source_sentence",
            {issue.code for issue in report.errors},
        )

    def test_cloze_prompt_allows_a_blank_after_a_prefix(self):
        question = ClozeQuestion(
            type="cloze",
            sentence_id="s3",
            prompt=GenderedText(
                male="הוא שם את הזרע ב____.",
                female="היא שמה את הזרע ב____.",
            ),
            answer="אדמה",
            accepted_answers=["אדמה"],
            options=["אדמה"],
        )

        report = validate_questions([question], self.episode, "he")

        self.assertNotIn(
            "cloze_prompt_not_source_sentence",
            {issue.code for issue in report.errors},
        )
        self.assertNotIn(
            "cloze_answer_not_in_sentence",
            {issue.code for issue in report.errors},
        )

    def test_english_quiz_rejects_hebrew_text(self):
        question = MultipleChoiceQuestion(
            type="multiple_choice",
            prompt="What did he take לגן?",
            options=["a", "b"],
            answer="a",
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn("quiz_english_hebrew_text", {issue.code for issue in report.errors})

    def test_hebrew_quiz_rejects_latin_text(self):
        question = MultipleChoiceQuestion(
            type="multiple_choice",
            prompt="מה הוא לקח garden?",
            options=["סל", "זרע"],
            answer="סל",
        )

        report = validate_questions([question], self.episode, "he")

        self.assertIn("quiz_hebrew_latin_text", {issue.code for issue in report.errors})

    def test_hebrew_quiz_allows_the_pet_token(self):
        question = MultipleChoiceQuestion(
            type="multiple_choice",
            prompt="{{pet_name}} לקח סל.",
            options=["סל", "זרע"],
            answer="סל",
        )
        report = ValidationReport()

        validate_question_language(question, "he", report, "questions[0]")

        self.assertTrue(report.ok)

    def test_empty_quiz_is_an_error(self):
        report = validate_questions([], self.episode, "en")

        self.assertIn("missing_quiz", {issue.code for issue in report.errors})

    def test_missing_question_type_is_a_warning(self):
        question = QuizDraft.model_validate(draft(EN_QUESTIONS[:1])).questions
        report = validate_questions(question, self.episode, "en")

        self.assertIn("quiz_type_missing", {issue.code for issue in report.warnings})

    def test_reorder_must_follow_the_story_sentence(self):
        question = ReorderQuestion(
            type="reorder",
            sentence_id="s2",
            prompt="Put the words in order.",
            items=["garden", "the", "to", "took"],
            correct_order=[4, 3, 1, 2],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn(
            "reorder_not_source_sentence", {issue.code for issue in report.errors}
        )

    def test_reorder_must_reference_a_sentence(self):
        question = ReorderQuestion(
            type="reorder",
            sentence_id=None,
            prompt="Put the words in order.",
            items=["took", "the", "to", "garden"],
            correct_order=[1, 2, 3, 4],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn("reorder_missing_sentence", {issue.code for issue in report.errors})

    def test_count_sequence_rejects_duplicate_options(self):
        question = CountSequenceQuestion(
            type="count_sequence",
            prompt="Choose the correct order.",
            options=[["a", "b"], ["a", "b"]],
            answer=["a", "b"],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn("count_duplicate_options", {issue.code for issue in report.errors})
        self.assertIn(
            "count_not_enough_options", {issue.code for issue in report.errors}
        )

    def test_count_sequence_options_must_reorder_the_same_steps(self):
        question = CountSequenceQuestion(
            type="count_sequence",
            prompt="Choose the correct order.",
            options=[["a", "b"], ["b", "a"], ["a", "b", "c"]],
            answer=["a", "b"],
        )

        report = validate_questions([question], self.episode, "en")

        self.assertIn(
            "count_options_not_permutations", {issue.code for issue in report.errors}
        )

    def test_invalid_reorder_order_is_rejected_by_the_schema(self):
        question = dict(EN_QUESTIONS[2])
        question["correct_order"] = [1, 2]

        with self.assertRaises(ValidationError):
            QuizDraft.model_validate(draft([question]))

    def test_answer_not_in_options_is_rejected_by_the_schema(self):
        question = dict(EN_QUESTIONS[1])
        question["answer"] = "a carrot"
        question["options"] = ["a basket", "a seed"]

        with self.assertRaises(ValidationError):
            QuizDraft.model_validate(draft([question]))


class QuizGenerationTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.config = make_config(self.root)
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def tearDown(self):
        self._temp.cleanup()

    def test_generates_a_quiz_with_the_configured_model(self):
        client = FakeLLMClient(responses=[draft(EN_QUESTIONS)], models=["qwen3:8b"])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
        )

        self.assertEqual(10, len(generation.questions))
        self.assertEqual(1, generation.attempts)
        self.assertEqual(self.config.models.quiz, client.calls[0]["model"])
        self.assertIn("questions", client.calls[0]["schema"]["properties"])
        definitions = [
            question
            for question in generation.questions
            if question.type == "definition"
        ]
        self.assertEqual(1, len(definitions))
        self.assertTrue(has_hebrew_letters(definitions[0].answer))

    def test_generates_hebrew_questions(self):
        client = FakeLLMClient(responses=[draft(HE_QUESTIONS)])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="he",
            targets=TARGETS,
        )

        self.assertEqual(10, len(generation.questions))
        counts = [
            question
            for question in generation.questions
            if question.type == "count_sequence"
        ]
        self.assertEqual(1, len(counts))
        self.assertEqual(
            [
                sentence.variants.he.male
                for sentence in self.episode.sentences
            ][:4],
            counts[0].answer,
        )
        self.assertEqual(self.config.models.hebrew, client.calls[0]["model"])

    def test_retries_semantic_validation_errors(self):
        bad = dict(EN_QUESTIONS[0])
        bad["answer"] = "basket"
        bad["accepted_answers"] = ["basket"]
        bad["options"] = ["basket", "garden"]
        client = FakeLLMClient(responses=[draft([bad]), draft(EN_QUESTIONS)])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
            max_attempts=2,
        )

        self.assertEqual(2, generation.attempts)
        self.assertIn("previous response was rejected", client.calls[1]["user"])

    def test_retries_schema_errors(self):
        bad = dict(EN_QUESTIONS[1])
        bad["answer"] = "a carrot"
        bad["options"] = ["a basket", "a seed"]
        client = FakeLLMClient(
            responses=[draft([*EN_QUESTIONS[:1], bad]), draft(EN_QUESTIONS)]
        )

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
            max_attempts=2,
        )

        self.assertEqual(2, generation.attempts)
        self.assertIn("previous response was rejected", client.calls[1]["user"])

    def test_fails_after_retries(self):
        bad = dict(EN_QUESTIONS[0])
        bad["answer"] = "basket"
        bad["accepted_answers"] = ["basket"]
        bad["options"] = ["basket"]
        client = FakeLLMClient(
            responses=[draft([bad]), draft([bad]), draft([bad]), draft([bad])]
        )

        with self.assertRaises(QuizGenerationError) as caught:
            generate_quiz(
                client=client,
                config=self.config,
                line=self.bundle.line,
                episode=self.episode,
                locale="en",
                targets=TARGETS,
                max_attempts=1,
            )

        self.assertEqual("en", caught.exception.locale)
        self.assertIn(
            "cloze_answer_not_in_sentence",
            {issue.code for issue in caught.exception.report.errors},
        )

    def test_builds_a_gender_stable_cloze_from_the_story(self):
        for locale in ("en", "he"):
            with self.subTest(locale=locale):
                question = build_cloze_question(self.episode, locale, TARGETS)

                self.assertIsNotNone(question)
                self.assertEqual("cloze", question.type)
                self.assertNotIn("____", question.answer)
                report = validate_questions([question], self.episode, locale)
                self.assertTrue(report.ok, [issue.code for issue in report.errors])

    def test_replaces_the_model_count_with_a_story_order_question(self):
        client = FakeLLMClient(responses=[draft(EN_QUESTIONS)])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
            max_attempts=1,
        )

        counts = [
            question
            for question in generation.questions
            if question.type == "count_sequence"
        ]
        self.assertEqual(1, len(counts))
        self.assertEqual(
            [
                sentence.variants.en.male
                for sentence in self.episode.sentences
            ][:4],
            counts[0].answer,
        )

    def test_builds_valid_reorder_and_count_questions(self):
        for locale in ("en", "he"):
            with self.subTest(locale=locale):
                reorder = build_reorder_question(self.episode, locale)
                count = build_count_sequence_question(self.episode, locale)

                self.assertIsNotNone(reorder)
                self.assertIsNotNone(count)
                report = validate_questions([reorder, count], self.episode, locale)
                self.assertTrue(report.ok, [issue.code for issue in report.errors])

    def test_builds_definition_questions_in_both_directions(self):
        for locale in ("en", "he"):
            with self.subTest(locale=locale):
                question = build_definition_question(
                    self.episode, locale, TARGETS
                )

                self.assertIsNotNone(question)
                self.assertEqual("definition", question.type)
                if locale == "en":
                    self.assertTrue(has_hebrew_letters(question.answer))
                else:
                    self.assertTrue(has_latin_letters(question.answer))
                report = validate_questions([question], self.episode, locale)
                self.assertTrue(report.ok, [issue.code for issue in report.errors])

    def test_definition_distractors_prefer_the_same_part_of_speech(self):
        targets = [
            VocabularyTarget(1, "seed", "זרע", "published", None, "noun"),
            VocabularyTarget(2, "plant", "צמח", "published", None, "noun"),
            VocabularyTarget(3, "run", "רוץ", "published", None, "verb"),
        ]

        question = build_definition_question(self.episode, "en", targets)

        self.assertIsNotNone(question)
        self.assertLess(
            question.options.index("צמח"),
            question.options.index("רוץ"),
        )

    def test_fills_a_missing_cloze_without_another_model_call(self):
        client = FakeLLMClient(responses=[draft(EN_QUESTIONS[1:])])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
            max_attempts=1,
        )

        self.assertEqual(10, len(generation.questions))
        self.assertGreaterEqual(
            sum(1 for question in generation.questions if question.type == "cloze"),
            1,
        )
        self.assertEqual(1, len(client.calls))
        self.assertIn(
            "quiz_questions_filled",
            {issue.code for issue in generation.report.warnings},
        )
        self.assertIn(
            "quiz_questions_topped_up",
            {issue.code for issue in generation.report.warnings},
        )

    def test_rebuilds_cloze_prompts_from_the_source_sentence(self):
        cloze = dict(EN_QUESTIONS[0])
        cloze["prompt"] = {
            "male": "He ____ the seed in the dirt.",
            "female": "She ____ the seed in the dirt.",
        }
        client = FakeLLMClient(responses=[draft([cloze, *EN_QUESTIONS[1:]])])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
            max_attempts=1,
        )

        self.assertEqual("He put the ____ in the dirt.", generation.questions[0].prompt.male)
        self.assertEqual(
            "She put the ____ in the dirt.", generation.questions[0].prompt.female
        )

    def test_drops_invalid_questions_when_enough_valid_ones_remain(self):
        bad = dict(EN_QUESTIONS[0])
        bad["answer"] = "basket"
        bad["accepted_answers"] = ["basket"]
        bad["options"] = ["basket"]
        client = FakeLLMClient(responses=[draft([*EN_QUESTIONS, bad])])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
            max_attempts=1,
        )

        self.assertEqual(10, len(generation.questions))
        self.assertIn(
            "quiz_questions_dropped",
            {issue.code for issue in generation.report.warnings},
        )

    def test_one_malformed_question_does_not_discard_the_draft(self):
        malformed = {
            "type": "reorder",
            "sentence_id": "s2",
            "prompt": "Put the words in order.",
            "items": ["He", "took", "a", "basket"],
            "correct_order": [1, 1, 3, 4],
        }
        client = FakeLLMClient(responses=[draft([*EN_QUESTIONS, malformed])])

        generation = generate_quiz(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
            max_attempts=1,
        )

        self.assertEqual(10, len(generation.questions))
        self.assertTrue(generation.report.ok)

    def test_fails_when_too_few_valid_questions_remain(self):
        bad = dict(EN_QUESTIONS[0])
        bad["answer"] = "basket"
        bad["accepted_answers"] = ["basket"]
        bad["options"] = ["basket"]
        client = FakeLLMClient(
            responses=[
                draft([*EN_QUESTIONS[:2], bad]),
                draft([bad]),
                draft([bad]),
                draft([bad]),
                draft([bad]),
            ]
        )

        with mock.patch(
            "questgen.tasks.quiz.build_reorder_question", return_value=None
        ), mock.patch(
            "questgen.tasks.quiz.build_count_sequence_question", return_value=None
        ), mock.patch(
            "questgen.tasks.quiz._generate_focused_question", return_value=None
        ):
            with self.assertRaises(QuizGenerationError):
                generate_quiz(
                    client=client,
                    config=self.config,
                    line=self.bundle.line,
                    episode=self.episode,
                    locale="en",
                    targets=TARGETS,
                    max_attempts=1,
                )

    def test_refuses_unapproved_english(self):
        self.episode.review.english = "generated"
        client = FakeLLMClient(responses=[])

        with self.assertRaises(QuizGenerationError) as caught:
            generate_quiz(
                client=client,
                config=self.config,
                line=self.bundle.line,
                episode=self.episode,
                locale="en",
            )

        self.assertIn(
            "english_story_not_approved",
            {issue.code for issue in caught.exception.report.errors},
        )
        self.assertEqual([], client.calls)

    def test_refuses_unapproved_hebrew(self):
        self.episode.review.hebrew = "generated"

        with self.assertRaises(QuizGenerationError) as caught:
            generate_quiz(
                client=FakeLLMClient(responses=[]),
                config=self.config,
                line=self.bundle.line,
                episode=self.episode,
                locale="he",
            )

        self.assertIn(
            "hebrew_story_not_approved",
            {issue.code for issue in caught.exception.report.errors},
        )

    def test_apply_sets_quiz_review_and_metadata(self):
        generation = generate_quiz(
            client=FakeLLMClient(responses=[draft(EN_QUESTIONS)]),
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
        )

        updated = apply_quiz_generation(
            self.episode,
            generation,
            config=self.config,
            client=FakeLLMClient(),
            building_steps=4,
        )

        self.assertEqual("generated", updated.review.quiz.en)
        self.assertEqual(4, updated.quizzes.en.sentence_building_steps)
        self.assertEqual(10, len(updated.quizzes.en.questions))
        self.assertEqual(
            generation.source_digest,
            updated.quiz_generation.en.source_digest,
        )
        self.assertEqual("quiz-v3", updated.quiz_generation.en.prompt_version)
        self.assertEqual(self.episode.quizzes.he, updated.quizzes.he)
        self.assertIsNone(updated.quiz_generation.he)

    def test_prompt_context_keeps_locales_separate(self):
        english = build_quiz_prompt_context(
            self.bundle.line, self.episode, "en", TARGETS
        )
        hebrew = build_quiz_prompt_context(
            self.bundle.line, self.episode, "he", TARGETS
        )

        english_text = " ".join(
            sentence["male"] + " " + sentence["female"]
            for sentence in english["sentences"]
        )
        hebrew_text = " ".join(
            sentence["male"] + " " + sentence["female"]
            for sentence in hebrew["sentences"]
        )

        self.assertFalse(has_hebrew_letters(english_text))
        self.assertFalse(has_latin_letters(hebrew_text.replace(PET_NAME_TOKEN, "")))

    def test_prompt_matches_golden_snapshot(self):
        prompt = render_quiz_prompt(
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="en",
            targets=TARGETS,
        )

        self.assertEqual(GOLDEN_PROMPT.read_text(encoding="utf-8"), prompt)

    def test_hebrew_prompt_uses_hebrew_sample_prompts(self):
        prompt = render_quiz_prompt(
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale="he",
            targets=TARGETS,
        )

        self.assertIn("שימו את המילים לפי הסדר.", prompt)
        self.assertIn("בחרו את הסדר הנכון.", prompt)
        self.assertNotIn("Put the words in order.", prompt)
        self.assertNotIn("Choose the correct order.", prompt)


class QuizStaleTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.config = make_config(self.root)
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def tearDown(self):
        self._temp.cleanup()

    def _applied(self, locale: str, questions):
        generation = generate_quiz(
            client=FakeLLMClient(responses=[draft(questions)]),
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            locale=locale,
            targets=TARGETS,
        )
        return apply_quiz_generation(
            self.episode,
            generation,
            config=self.config,
            client=FakeLLMClient(),
            building_steps=3,
        )

    def test_editing_the_story_invalidates_the_quiz(self):
        updated = self._applied("en", EN_QUESTIONS)
        self.assertTrue(validate_quiz(updated, "en").ok)

        updated.sentences[0].variants.en.male += " Today."

        report = validate_quiz(updated, "en")

        self.assertIn("quiz_source_changed", {issue.code for issue in report.errors})

    def test_changing_targets_invalidates_the_quiz(self):
        updated = self._applied("en", EN_QUESTIONS)

        updated.targets[1].sentence_key = None

        report = validate_quiz(updated, "en")

        self.assertIn("quiz_source_changed", {issue.code for issue in report.errors})

    def test_hebrew_edits_do_not_invalidate_the_english_quiz(self):
        updated = self._applied("en", EN_QUESTIONS)

        updated.sentences[0].variants.he.male += " מאוד"

        self.assertTrue(validate_quiz(updated, "en").ok)

    def test_stale_review_status_is_an_error(self):
        updated = self._applied("he", HE_QUESTIONS)
        updated.review.quiz.he = "stale"

        report = validate_quiz(updated, "he")

        self.assertIn("quiz_stale", {issue.code for issue in report.errors})


if __name__ == "__main__":
    unittest.main()
