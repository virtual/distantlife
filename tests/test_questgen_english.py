from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from questgen.config import load_config
from questgen.content import load_bundle
from questgen.schemas import Sentence, SentenceVariants
from questgen.tasks.english import (
    EnglishDraft,
    EnglishGenerationError,
    apply_english_generation,
    build_prompt_context,
    draft_to_sentences,
    generate_english,
    render_english_prompt,
    validate_english_sentences,
)
from questgen.testing import FakeLLMClient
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
    / "english_generate_golden.txt"
)

TARGETS = [
    VocabularyTarget(136, "hunger", "רעב", "published", None),
    VocabularyTarget(140, "garden", "גן", "published", "garden"),
]

VALID_DRAFT = {
    "sentences": [
        {
            "male": "{{pet_name}} felt hunger.",
            "female": "{{pet_name}} felt hunger.",
            "targets": [136],
        },
        {
            "male": "He walked to the garden.",
            "female": "She walked to the garden.",
            "targets": [140],
        },
        {
            "male": "He planted a seed.",
            "female": "She planted a seed.",
            "targets": [],
        },
    ]
}


def make_config(root: Path):
    return load_config(
        root=root,
        environ={"QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts")},
    )


class EnglishGenerationTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.config = make_config(self.root)
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def tearDown(self):
        self._temp.cleanup()

    def test_generates_stable_keys_and_metadata(self):
        client = FakeLLMClient(responses=[VALID_DRAFT], models=["qwen3:8b"])

        generation = generate_english(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
        )

        self.assertEqual(1, generation.attempts)
        self.assertEqual(["s1", "s2", "s3"], [s.key for s in generation.sentences])
        self.assertEqual("qwen3:8b", client.calls[0]["model"])
        self.assertIn("sentences", client.calls[0]["schema"]["properties"])

    def test_retries_when_validation_fails(self):
        invalid = {"sentences": [{"male": "", "female": ""}]}
        client = FakeLLMClient(responses=[invalid, VALID_DRAFT])

        generation = generate_english(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
            max_attempts=2,
        )

        self.assertEqual(2, generation.attempts)
        self.assertIn("previous response was rejected", client.calls[1]["user"])
        self.assertIn("male variant is empty", client.calls[1]["user"])

    def test_retries_when_schema_is_invalid(self):
        client = FakeLLMClient(responses=[{"sentences": "nope"}, VALID_DRAFT])

        generation = generate_english(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
            max_attempts=2,
        )

        self.assertEqual(2, generation.attempts)
        self.assertIn("previous response was rejected", client.calls[1]["user"])

    def test_fails_when_a_pinned_target_is_missing(self):
        missing_garden = {
            "sentences": [
                VALID_DRAFT["sentences"][0],
                {
                    "male": "He walked to the park.",
                    "female": "She walked to the park.",
                },
                VALID_DRAFT["sentences"][2],
            ]
        }
        client = FakeLLMClient(responses=[missing_garden])

        with self.assertRaises(EnglishGenerationError) as caught:
            generate_english(
                client=client,
                config=self.config,
                line=self.bundle.line,
                episode=self.episode,
                targets=TARGETS,
                max_attempts=1,
            )

        codes = {issue.code for issue in caught.exception.report.errors}
        self.assertIn("target_not_in_pinned_sentence", codes)

    def test_apply_marks_downstream_state_stale(self):
        client = FakeLLMClient(responses=[VALID_DRAFT])
        generation = generate_english(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
        )

        line, episode = apply_english_generation(
            self.bundle.line,
            self.episode,
            generation,
            config=self.config,
            client=client,
        )

        self.assertEqual("generated", episode.review.english)
        self.assertEqual("stale", episode.review.hebrew)
        self.assertTrue(all(sentence.hebrew_stale for sentence in episode.sentences))
        self.assertEqual("stale", episode.review.quiz.en)
        self.assertEqual("stale", episode.review.quiz.he)
        self.assertEqual("stale", line.review.summary)
        self.assertEqual("english-v1", episode.generation.prompt_version)
        self.assertTrue(episode.generation.generated_at.endswith("Z"))

    def test_prompt_matches_golden_snapshot(self):
        prompt = render_english_prompt(
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
            existing_keys=[sentence.key for sentence in self.episode.sentences],
        )

        self.assertEqual(GOLDEN_PROMPT.read_text(encoding="utf-8"), prompt)

    def test_prompt_context_pins_target_to_slot(self):
        context = build_prompt_context(
            self.bundle.line,
            self.episode,
            TARGETS,
            [sentence.key for sentence in self.episode.sentences],
        )

        pinned = [target for target in context["targets"] if target["sentence_key"] == "s2"]
        self.assertEqual(2, pinned[0]["slot"])


class DraftKeyTestCase(unittest.TestCase):
    def setUp(self):
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def test_reuses_existing_keys_in_array_order(self):
        reordered = self.episode.model_copy(deep=True)
        reordered.sentences = [
            self.episode.sentences[1],
            self.episode.sentences[0],
            self.episode.sentences[2],
        ]
        draft = EnglishDraft.model_validate(VALID_DRAFT)

        sentences = draft_to_sentences(
            draft,
            reordered,
            [sentence.key for sentence in reordered.sentences],
        )

        self.assertEqual(["s2", "s1", "s3"], [sentence.key for sentence in sentences])
        self.assertEqual(
            reordered.sentences[0].variants.he,
            sentences[0].variants.he,
        )
        self.assertTrue(sentences[0].hebrew_stale)

    def test_new_sentences_continue_after_the_highest_key(self):
        draft = EnglishDraft.model_validate(
            {
                "sentences": VALID_DRAFT["sentences"]
                + [
                    {
                        "male": "He smiled.",
                        "female": "She smiled.",
                    }
                ]
            }
        )

        sentences = draft_to_sentences(
            draft,
            self.episode,
            [sentence.key for sentence in self.episode.sentences],
        )

        self.assertEqual(["s1", "s2", "s3", "s4"], [s.key for s in sentences])


class EnglishValidationTestCase(unittest.TestCase):
    def setUp(self):
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def test_fixture_draft_passes_target_coverage(self):
        report = validate_english_sentences(
            self.episode.sentences,
            self.episode,
            TARGETS,
        )

        self.assertTrue(report.ok, [issue.message for issue in report.errors])

    def test_missing_pinned_target_is_an_error(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[1].variants.en.male = "He walked to the park."
        episode.sentences[1].variants.en.female = "She walked to the park."

        report = validate_english_sentences(episode.sentences, episode, TARGETS)

        self.assertIn(
            "target_not_in_pinned_sentence",
            {issue.code for issue in report.errors},
        )

    def test_empty_variants_are_errors(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[0].variants.en.male = ""

        report = validate_english_sentences(episode.sentences, episode, TARGETS)

        self.assertIn("empty_english_variant", {issue.code for issue in report.errors})

    def test_long_sentences_are_warnings(self):
        sentence = Sentence(
            key="s4",
            variants=SentenceVariants(
                en={
                    "male": "He walked to the garden with a basket and a seed and a carrot today.",
                    "female": "She walked to the garden with a basket and a seed and a carrot today.",
                }
            ),
        )

        report = validate_english_sentences(
            [*self.episode.sentences, sentence],
            self.episode,
            TARGETS,
        )

        self.assertIn("sentence_too_long", {issue.code for issue in report.warnings})

    def test_rare_words_are_warnings(self):
        sentence = Sentence(
            key="s4",
            variants=SentenceVariants(
                en={"male": "He saw a quokka.", "female": "She saw a quokka."}
            ),
        )

        report = validate_english_sentences(
            [*self.episode.sentences, sentence],
            self.episode,
            TARGETS,
        )

        self.assertIn("rare_english_word", {issue.code for issue in report.warnings})


if __name__ == "__main__":
    unittest.main()
