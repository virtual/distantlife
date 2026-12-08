from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from questgen.config import load_config
from questgen.content import load_bundle
from questgen.hebrew_text import has_hebrew_letters, has_latin_letters
from questgen.schemas import PET_NAME_TOKEN, GenderedText
from questgen.tasks.summary import (
    SummaryGenerationError,
    apply_summary_generation,
    build_summary_prompt_context,
    generate_summary,
    render_summary_prompt,
    validate_summaries,
    validate_summary,
    validate_summary_text,
)
from questgen.testing import FakeLLMClient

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
    / "summary_generate_golden.txt"
)

EN_SUMMARY = "{{pet_name}} finds a carrot in the garden and brings it home."
HE_SUMMARY = "{{pet_name}} מוצא גזר בגן ומביא אותו הביתה."

EP02_HEBREW = {
    "s1": {"male": "הוא משקה את הזרע כל בוקר.", "female": "היא משקה את הזרע כל בוקר."},
    "s2": {"male": "יום אחד נבט ירוק קטן מופיע.", "female": "יום אחד נבט ירוק קטן מופיע."},
}


def make_config(root: Path):
    return load_config(
        root=root,
        environ={"QUESTGEN_PROMPTS_DIR": str(REPO_ROOT / "questgen" / "prompts")},
    )


def approved_bundle():
    """Return the fixture line with every episode approved for both locales."""
    bundle = load_bundle(FIXTURE_LINE)
    line = bundle.line.model_copy(deep=True)
    episodes = {}
    for episode_id, episode in bundle.episodes.items():
        episode = episode.model_copy(deep=True)
        episode.review.english = "approved"
        episode.review.hebrew = "approved"
        for sentence in episode.sentences:
            if sentence.variants.he is None:
                texts = EP02_HEBREW[sentence.key]
                sentence.variants.he = GenderedText(**texts)
        episodes[episode_id] = episode
    return line, episodes


class SummaryTextTestCase(unittest.TestCase):
    def test_english_summary_must_not_contain_hebrew(self):
        report = validate_summary_text("Faun picks a carrot מגן.", "en")

        self.assertIn(
            "english_summary_hebrew_text",
            {issue.code for issue in report.errors},
        )

    def test_english_summary_accepts_the_pet_token(self):
        report = validate_summary_text(EN_SUMMARY, "en")

        self.assertTrue(report.ok, [issue.message for issue in report.errors])

    def test_hebrew_summary_must_not_contain_latin_text(self):
        report = validate_summary_text("Faun הולך לגן.", "he")

        self.assertIn(
            "hebrew_summary_latin_text",
            {issue.code for issue in report.errors},
        )

    def test_hebrew_summary_allows_the_pet_token(self):
        report = validate_summary_text(HE_SUMMARY, "he")

        self.assertTrue(report.ok, [issue.message for issue in report.errors])

    def test_hebrew_summary_rejects_parenthetical_glosses(self):
        report = validate_summary_text("{{pet_name}} הולך לגן (garden).", "he")

        codes = {issue.code for issue in report.errors}
        self.assertIn("hebrew_summary_parenthetical", codes)
        self.assertIn("hebrew_summary_latin_text", codes)

    def test_empty_summary_is_an_error(self):
        report = validate_summary_text("   ", "en")

        self.assertIn("empty_summary", {issue.code for issue in report.errors})

    def test_long_summary_is_a_warning(self):
        report = validate_summary_text("word " * 60, "en")

        self.assertIn("summary_too_long", {issue.code for issue in report.warnings})

    def test_short_summary_is_a_warning(self):
        report = validate_summary_text("Short.", "en")

        self.assertIn("summary_too_short", {issue.code for issue in report.warnings})


class SummaryGenerationTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.config = make_config(self.root)
        self.line, self.episodes = approved_bundle()

    def tearDown(self):
        self._temp.cleanup()

    def test_generates_english_from_english_sources(self):
        client = FakeLLMClient(
            responses=[{"summary": EN_SUMMARY}],
            models=["aya-expanse:8b"],
        )

        generation = generate_summary(
            client=client,
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="en",
        )

        self.assertEqual(EN_SUMMARY, generation.text)
        self.assertEqual("en", generation.locale)
        self.assertEqual(1, generation.attempts)
        self.assertEqual(self.config.models.summary, client.calls[0]["model"])
        self.assertIn("summary", client.calls[0]["schema"]["properties"])

    def test_generates_hebrew_from_hebrew_sources(self):
        client = FakeLLMClient(responses=[{"summary": HE_SUMMARY}])

        generation = generate_summary(
            client=client,
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="he",
        )

        self.assertEqual(HE_SUMMARY, generation.text)
        prompt = client.calls[0]["user"]
        self.assertIn("Approved Hebrew story", prompt)
        self.assertIn("הוא לקח סל לגן.", prompt)
        self.assertNotIn("He took a basket", prompt)

    def test_retries_mixed_language_output(self):
        client = FakeLLMClient(
            responses=[
                {"summary": "Faun הולך לגן."},
                {"summary": HE_SUMMARY},
            ]
        )

        generation = generate_summary(
            client=client,
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="he",
            max_attempts=2,
        )

        self.assertEqual(2, generation.attempts)
        self.assertIn("previous response was rejected", client.calls[1]["user"])
        self.assertIn("Latin letters", client.calls[1]["user"])

    def test_fails_after_retries(self):
        client = FakeLLMClient(responses=[{"summary": "Faun הולך לגן."}])

        with self.assertRaises(SummaryGenerationError) as caught:
            generate_summary(
                client=client,
                config=self.config,
                line=self.line,
                episodes=self.episodes,
                locale="he",
                max_attempts=1,
            )

        self.assertEqual("he", caught.exception.locale)
        self.assertIn(
            "hebrew_summary_latin_text",
            {issue.code for issue in caught.exception.report.errors},
        )

    def test_refuses_unapproved_english(self):
        self.episodes["garden-adventure-ep02"].review.english = "generated"
        client = FakeLLMClient(responses=[])

        with self.assertRaises(SummaryGenerationError) as caught:
            generate_summary(
                client=client,
                config=self.config,
                line=self.line,
                episodes=self.episodes,
                locale="en",
            )

        self.assertIn(
            "english_story_not_approved",
            {issue.code for issue in caught.exception.report.errors},
        )
        self.assertEqual([], client.calls)

    def test_refuses_unapproved_hebrew(self):
        self.episodes["garden-adventure-ep01"].review.hebrew = "generated"

        with self.assertRaises(SummaryGenerationError) as caught:
            generate_summary(
                client=FakeLLMClient(responses=[]),
                config=self.config,
                line=self.line,
                episodes=self.episodes,
                locale="he",
            )

        self.assertIn(
            "hebrew_story_not_approved",
            {issue.code for issue in caught.exception.report.errors},
        )

    def test_apply_records_locale_and_digest(self):
        generation = generate_summary(
            client=FakeLLMClient(responses=[{"summary": EN_SUMMARY}]),
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="en",
        )

        updated = apply_summary_generation(
            self.line,
            generation,
            config=self.config,
            client=FakeLLMClient(),
        )

        self.assertEqual(EN_SUMMARY, updated.locales.en.summary)
        self.assertEqual(self.line.locales.he.summary, updated.locales.he.summary)
        self.assertEqual("generated", updated.review.summary)
        self.assertEqual(
            generation.source_digest,
            updated.summary_generation.en.source_digest,
        )
        self.assertEqual("summary-v1", updated.summary_generation.en.prompt_version)
        self.assertIsNone(updated.summary_generation.he)

    def test_prompt_context_keeps_locales_separate(self):
        english = build_summary_prompt_context(self.line, self.episodes, "en")
        hebrew = build_summary_prompt_context(self.line, self.episodes, "he")

        english_text = [
            sentence["text"]
            for episode in english["episodes"]
            for sentence in episode["sentences"]
        ]
        hebrew_text = [
            sentence["text"]
            for episode in hebrew["episodes"]
            for sentence in episode["sentences"]
        ]

        self.assertTrue(all(not has_hebrew_letters(text) for text in english_text))
        self.assertTrue(
            all(
                not has_latin_letters(text.replace(PET_NAME_TOKEN, ""))
                for text in hebrew_text
            )
        )

    def test_prompt_matches_golden_snapshot(self):
        prompt = render_summary_prompt(
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="en",
        )

        self.assertEqual(GOLDEN_PROMPT.read_text(encoding="utf-8"), prompt)


class SummaryValidationTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.config = make_config(self.root)
        self.line, self.episodes = approved_bundle()

    def tearDown(self):
        self._temp.cleanup()

    def test_fixture_summaries_pass(self):
        report = validate_summaries(self.line, self.episodes)

        self.assertTrue(report.ok, [issue.message for issue in report.errors])

    def test_stale_review_status_is_reported_once(self):
        self.line.review.summary = "stale"

        report = validate_summaries(self.line, self.episodes)

        stale = [issue for issue in report.errors if issue.code == "summary_stale"]
        self.assertEqual(1, len(stale))

    def test_editing_a_source_sentence_invalidates_the_summary(self):
        generation = generate_summary(
            client=FakeLLMClient(responses=[{"summary": EN_SUMMARY}]),
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="en",
        )
        updated = apply_summary_generation(
            self.line,
            generation,
            config=self.config,
            client=FakeLLMClient(),
        )
        self.assertTrue(validate_summary(updated, self.episodes, "en").ok)

        self.episodes["garden-adventure-ep01"].sentences[0].variants.en.male += " Today."

        report = validate_summary(updated, self.episodes, "en")

        self.assertIn(
            "summary_source_changed",
            {issue.code for issue in report.errors},
        )

    def test_reordering_sentences_invalidates_the_summary(self):
        generation = generate_summary(
            client=FakeLLMClient(responses=[{"summary": HE_SUMMARY}]),
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="he",
        )
        updated = apply_summary_generation(
            self.line,
            generation,
            config=self.config,
            client=FakeLLMClient(),
        )

        episode = self.episodes["garden-adventure-ep01"]
        episode.sentences.reverse()

        report = validate_summary(updated, self.episodes, "he")

        self.assertIn(
            "summary_source_changed",
            {issue.code for issue in report.errors},
        )

    def test_hebrew_edits_do_not_invalidate_the_english_summary(self):
        generation = generate_summary(
            client=FakeLLMClient(responses=[{"summary": EN_SUMMARY}]),
            config=self.config,
            line=self.line,
            episodes=self.episodes,
            locale="en",
        )
        updated = apply_summary_generation(
            self.line,
            generation,
            config=self.config,
            client=FakeLLMClient(),
        )

        self.episodes["garden-adventure-ep01"].sentences[0].variants.he.male += " מאוד"

        self.assertTrue(validate_summary(updated, self.episodes, "en").ok)


if __name__ == "__main__":
    unittest.main()
