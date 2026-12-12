from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from questgen.config import load_config
from questgen.content import load_bundle
from questgen.hebrew_text import contains_hebrew_target, strip_niqqud
from questgen.schemas import GenderedText
from questgen.tasks.hebrew import (
    HebrewTranslationError,
    apply_hebrew_translation,
    render_hebrew_prompt,
    translate_hebrew,
    validate_hebrew_sentences,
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
    / "hebrew_translate_golden.txt"
)

TARGETS = [
    VocabularyTarget(136, "hunger", "רעב", "published", None),
    VocabularyTarget(140, "garden", "גן", "published", "garden"),
]

HEBREW_RESPONSES = [
    {"male": "הוא היה רעב מאוד.", "female": "היא הייתה רעבה מאוד."},
    {"male": "הוא לקח סל לגן.", "female": "היא לקחה סל לגן."},
    {"male": "הוא שם את הזרע באדמה.", "female": "היא שמה את הזרע באדמה."},
]


def make_config(root: Path):
    return load_config(
        root=root,
        environ={"QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts")},
    )


class HebrewTextTestCase(unittest.TestCase):
    def test_strips_niqqud(self):
        self.assertEqual("גן", strip_niqqud("גַּן"))

    def test_matches_prefix_particles_and_suffixes(self):
        self.assertTrue(contains_hebrew_target("הוא הלך לגן.", "גן"))
        self.assertTrue(contains_hebrew_target("יש גנים רבים.", "גן"))
        self.assertFalse(contains_hebrew_target("הוא הלך הביתה.", "גן"))

    def test_matches_with_niqqud_in_the_target(self):
        self.assertTrue(contains_hebrew_target("הוא הלך לגן.", "גַּן"))


class HebrewTranslationTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.config = make_config(self.root)
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def tearDown(self):
        self._temp.cleanup()

    def test_translates_every_sentence_one_call_at_a_time(self):
        client = FakeLLMClient(responses=HEBREW_RESPONSES, models=["aya-expanse:8b"])

        translation = translate_hebrew(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
        )

        self.assertEqual(["s1", "s2", "s3"], translation.translated_keys)
        self.assertEqual(3, translation.attempts)
        self.assertEqual(3, len(client.calls))
        self.assertEqual("aya-expanse:8b", client.calls[0]["model"])
        self.assertEqual(
            "הוא לקח סל לגן.",
            translation.sentences[1].variants.he.male,
        )
        self.assertFalse(any(sentence.hebrew_stale for sentence in translation.sentences))

    def test_refuses_when_english_is_not_approved(self):
        episode = self.bundle.episodes["garden-adventure-ep02"]
        client = FakeLLMClient(responses=[])

        with self.assertRaises(HebrewTranslationError) as caught:
            translate_hebrew(
                client=client,
                config=self.config,
                line=self.bundle.line,
                episode=episode,
                targets=[],
            )

        self.assertIn(
            "english_not_approved",
            {issue.code for issue in caught.exception.report.errors},
        )
        self.assertEqual([], client.calls)

    def test_stale_only_translates_missing_and_stale_rows(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[0].hebrew_stale = True
        episode.sentences[1].variants.he = None
        client = FakeLLMClient(responses=[HEBREW_RESPONSES[0], HEBREW_RESPONSES[1]])

        translation = translate_hebrew(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=episode,
            targets=TARGETS,
            stale_only=True,
        )

        self.assertEqual(["s1", "s2"], translation.translated_keys)
        self.assertEqual(2, len(client.calls))
        self.assertEqual(
            self.episode.sentences[2].variants.he,
            translation.sentences[2].variants.he,
        )
        self.assertFalse(translation.sentences[0].hebrew_stale)
        self.assertFalse(translation.sentences[1].hebrew_stale)

    def test_retries_a_latin_transliteration(self):
        bad = {"male": "הוא took סל.", "female": "היא לקחה סל."}
        client = FakeLLMClient(
            responses=[bad, HEBREW_RESPONSES[0], HEBREW_RESPONSES[1], HEBREW_RESPONSES[2]]
        )

        translation = translate_hebrew(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
            max_attempts=2,
        )

        self.assertEqual(4, translation.attempts)
        self.assertIn("previous response was rejected", client.calls[1]["user"])
        self.assertIn("Latin letters", client.calls[1]["user"])

    def test_fails_after_retries_without_writing(self):
        bad = {"male": "הוא took סל.", "female": "היא לקחה סל."}
        client = FakeLLMClient(responses=[bad])

        with self.assertRaises(HebrewTranslationError) as caught:
            translate_hebrew(
                client=client,
                config=self.config,
                line=self.bundle.line,
                episode=self.episode,
                targets=TARGETS,
                max_attempts=1,
            )

        self.assertEqual("s1", caught.exception.sentence_key)
        self.assertIn(
            "hebrew_latin_text",
            {issue.code for issue in caught.exception.report.errors},
        )

    def test_fails_when_a_pinned_target_is_missing(self):
        missing_garden = {
            "male": "הוא לקח סל.",
            "female": "היא לקחה סל.",
        }
        client = FakeLLMClient(
            responses=[HEBREW_RESPONSES[0], missing_garden],
        )

        with self.assertRaises(HebrewTranslationError) as caught:
            translate_hebrew(
                client=client,
                config=self.config,
                line=self.bundle.line,
                episode=self.episode,
                targets=TARGETS,
                max_attempts=1,
            )

        self.assertEqual("s2", caught.exception.sentence_key)
        self.assertIn(
            "hebrew_target_missing",
            {issue.code for issue in caught.exception.report.errors},
        )

    def test_apply_marks_downstream_state_stale(self):
        client = FakeLLMClient(responses=HEBREW_RESPONSES)
        translation = translate_hebrew(
            client=client,
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            targets=TARGETS,
        )

        line, episode = apply_hebrew_translation(
            self.bundle.line,
            self.episode,
            translation,
            config=self.config,
            client=client,
        )

        self.assertEqual("generated", episode.review.hebrew)
        self.assertEqual("hebrew-v1", episode.hebrew_generation.prompt_version)
        self.assertEqual("stale", episode.review.quiz.he)
        self.assertEqual("stale", line.review.summary)

    def test_prompt_matches_golden_snapshot(self):
        prompt = render_hebrew_prompt(
            config=self.config,
            line=self.bundle.line,
            episode=self.episode,
            sentence=self.episode.sentences[1],
            targets=TARGETS,
        )

        self.assertEqual(GOLDEN_PROMPT.read_text(encoding="utf-8"), prompt)


class HebrewValidationTestCase(unittest.TestCase):
    def setUp(self):
        self.bundle = load_bundle(FIXTURE_LINE)
        self.episode = self.bundle.episodes["garden-adventure-ep01"]

    def test_fixture_passes(self):
        report = validate_hebrew_sentences(self.episode.sentences, self.episode, TARGETS)

        self.assertTrue(report.ok, [issue.message for issue in report.errors])

    def test_latin_letters_are_errors(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[0].variants.he.male = "הוא was רעב."

        report = validate_hebrew_sentences(episode.sentences, episode, TARGETS)

        self.assertIn("hebrew_latin_text", {issue.code for issue in report.errors})

    def test_parenthetical_glosses_are_errors(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[0].variants.he.male = "הוא היה רעב (hungry)."

        report = validate_hebrew_sentences(episode.sentences, episode, TARGETS)

        self.assertIn("hebrew_parenthetical", {issue.code for issue in report.errors})

    def test_pet_name_placeholder_is_allowed(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[0].variants.he.male = "{{pet_name}} היה רעב מאוד."
        episode.sentences[0].variants.he.female = "{{pet_name}} הייתה רעבה מאוד."

        report = validate_hebrew_sentences(episode.sentences, episode, TARGETS)

        codes = {issue.code for issue in report.errors}
        self.assertNotIn("hebrew_latin_text", codes)
        self.assertNotIn("hebrew_parenthetical", codes)
        self.assertNotIn("hebrew_missing_letters", codes)

    def test_missing_variants_are_errors(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[0].variants.he = None

        report = validate_hebrew_sentences(episode.sentences, episode, TARGETS)

        self.assertIn("missing_hebrew_variant", {issue.code for issue in report.errors})

    def test_stale_rows_are_errors(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[0].hebrew_stale = True

        report = validate_hebrew_sentences(episode.sentences, episode, TARGETS)

        self.assertIn("stale_hebrew", {issue.code for issue in report.errors})

    def test_alignment_mismatch_is_an_error(self):
        report = validate_hebrew_sentences(
            self.episode.sentences[:2],
            self.episode,
            TARGETS,
        )

        self.assertIn("hebrew_alignment", {issue.code for issue in report.errors})

    def test_missing_hebrew_target_is_an_error(self):
        episode = self.episode.model_copy(deep=True)
        episode.sentences[1].variants.he = GenderedText(
            male="הוא לקח סל.",
            female="היא לקחה סל.",
        )

        report = validate_hebrew_sentences(episode.sentences, episode, TARGETS)

        self.assertIn(
            "hebrew_target_not_in_pinned_sentence",
            {issue.code for issue in report.errors},
        )


if __name__ == "__main__":
    unittest.main()
