import tempfile
import unittest
from pathlib import Path

import tests.support  # noqa: F401  (provides an isolated SQLITE_DB_PATH)
from normalization import strip_nikkud
from quest_content import (
    apply_personalization,
    get_locale_view,
    get_vocabulary_with_translations,
    load_and_personalize_quest,
    load_episode_from_quest,
    load_quest_content,
    list_quest_ids,
    replace_tokens,
    resolve_gender_variant,
    validate_quest_content,
    validate_quest_file,
)


class QuestContentSchemaTestCase(unittest.TestCase):
    """Validation tests for JSON-based quest content."""

    def test_published_quest_files_validate(self):
        published = [
            path
            for path in Path("quests").glob("*/*.json")
            if path.parent.name == path.stem
        ]
        self.assertTrue(published)
        for path in published:
            with self.subTest(quest=path.stem):
                errors = validate_quest_file(path)
                self.assertEqual([], errors, f"{path} has schema errors: {errors}")

    def test_pet_restrictions_are_present(self):
        quest = load_quest_content("garden-adventure", locale="en")
        self.assertEqual([10], quest.get("allowed_pet_type_ids"))

    def test_list_quest_ids_excludes_legacy_underscore_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for quest_id in ("canonical-quest", "legacy_quest"):
                folder = root / quest_id
                folder.mkdir()
                (folder / f"{quest_id}.json").write_text("{}", encoding="utf-8")
            self.assertEqual(["canonical-quest"], list_quest_ids(root))

    def test_episode_ids_are_unique_within_each_quest(self):
        for quest_id in list_quest_ids():
            quest_obj = load_quest_content(quest_id, locale="en")
            quest = get_locale_view(quest_obj, "en")
            episode_ids = [episode.get("episode_id") for episode in quest.get("episodes", [])]
            self.assertEqual(
                len(episode_ids),
                len(set(episode_ids)),
                f"Duplicate episode_id in {quest_id}: {episode_ids}",
            )

    def test_locale_parity_for_quest_and_episode_ids(self):
        for quest_id in list_quest_ids():
            quest_obj_en = load_quest_content(quest_id, locale="en")
            quest_obj_he = load_quest_content(quest_id, locale="he")
            quest_en = get_locale_view(quest_obj_en, "en")
            quest_he = get_locale_view(quest_obj_he, "he")

            self.assertEqual(quest_en.get("quest_id"), quest_he.get("quest_id"))
            self.assertEqual(quest_en.get("quest_line_id"), quest_he.get("quest_line_id"))
            self.assertEqual(
                quest_en.get("allowed_pet_type_ids"),
                quest_he.get("allowed_pet_type_ids"),
            )

            en_episode_ids = [ep.get("episode_id") for ep in quest_en.get("episodes", [])]
            he_episode_ids = [ep.get("episode_id") for ep in quest_he.get("episodes", [])]
            self.assertEqual(en_episode_ids, he_episode_ids)


class QuestRuntimeTestCase(unittest.TestCase):
    """Tests for quest runtime helpers: personalization, token replacement, gender resolution."""

    def test_resolve_gender_variant_male(self):
        text_obj = {
            "male": "He planted it.",
            "female": "She planted it.",
        }
        resolved = resolve_gender_variant(text_obj, gender="male")
        self.assertEqual("He planted it.", resolved)

    def test_resolve_gender_variant_falls_back_to_the_other_gender(self):
        text_obj = {"male": "He did it."}
        resolved = resolve_gender_variant(text_obj, gender="female")
        self.assertEqual("He did it.", resolved)

    def test_resolve_gender_variant_ignores_neutral(self):
        text_obj = {"neutral": "Done."}
        resolved = resolve_gender_variant(text_obj, gender="male")
        self.assertEqual("", resolved)

    def test_resolve_gender_variant_plain_string(self):
        text = "This is a plain string."
        resolved = resolve_gender_variant(text, gender="male")
        self.assertEqual("This is a plain string.", resolved)

    def test_replace_tokens_pet_name(self):
        text = "Hello {{pet_name}}, let's go!"
        result = replace_tokens(text, pet_name="Fluffy")
        self.assertEqual("Hello Fluffy, let's go!", result)

    def test_replace_tokens_multiple_occurrences(self):
        text = "{{pet_name}} met {{pet_name}} in the garden."
        result = replace_tokens(text, pet_name="Dragon")
        self.assertEqual("Dragon met Dragon in the garden.", result)

    def test_replace_tokens_html_escaping(self):
        text = "Pet: {{pet_name}}"
        result = replace_tokens(text, pet_name="<script>")
        self.assertEqual("Pet: &lt;script&gt;", result)

    def test_apply_personalization_gender_and_tokens(self):
        obj = {
            "story": {
                "male": "He went to {{pet_name}}'s house.",
                "female": "She went to {{pet_name}}'s house.",
            }
        }
        result = apply_personalization(obj, gender="male", pet_name="Dragon")
        self.assertEqual("He went to Dragon's house.", result["story"])

    def test_apply_personalization_recursive_lists(self):
        obj = [
            {"text": {"male": "First: {{pet_name}}", "female": "First: {{pet_name}}"}},
            {"text": {"male": "Second: {{pet_name}}", "female": "Second: {{pet_name}}"}},
        ]
        result = apply_personalization(obj, pet_name="Faun")
        self.assertEqual("First: Faun", result[0]["text"])
        self.assertEqual("Second: Faun", result[1]["text"])

    def test_load_and_personalize_quest_replaces_tokens(self):
        quest = load_and_personalize_quest("garden-adventure", locale="en", pet_name="MagicFaun")
        # Check that {{pet_name}} is replaced in personalized story sentences
        first_episode_story = quest["episodes"][0]["story_sentences"][0]
        self.assertIn("MagicFaun", first_episode_story)
        # Verify token placeholder was replaced, not just concatenated
        self.assertNotIn("{{pet_name}}", first_episode_story)

    def test_load_and_personalize_quest_gender_resolution(self):
        quest = load_and_personalize_quest(
            "garden-adventure", locale="en", gender="female", pet_name="Cerbie"
        )
        first_sentence = quest["episodes"][0]["story_sentences"][0]
        self.assertIsInstance(first_sentence, str)

    def test_load_episode_exposes_resolved_vocabulary_target_ids(self):
        _, episode = load_episode_from_quest(
            "garden-adventure",
            "garden-adventure-ep1",
            locale="en",
            pet_name="Cerbie",
        )
        self.assertIn("resolved_vocabulary_target_ids", episode)
        self.assertIsInstance(episode["resolved_vocabulary_target_ids"], list)
        self.assertGreater(len(episode["resolved_vocabulary_target_ids"]), 0)


class QuestVocabularyDirectionTestCase(unittest.TestCase):
    """Quest targets must resolve into the learner's language, both ways."""

    # Garden Adventure targets: sense IDs authored on the Hebrew side.
    TARGETS = [136, 138, 140, 142, 150]
    ENGLISH = ["hunger", "basket", "garden", "seed", "carrot"]
    HEBREW = ["רעב", "סל", "גן", "זרע", "גזר"]

    def test_english_learner_resolves_hebrew_targets(self):
        vocabulary = get_vocabulary_with_translations(
            self.TARGETS, learning_lang_id=1, preferred_lang_id=2
        )
        self.assertEqual(self.ENGLISH, [item["word"] for item in vocabulary])
        self.assertEqual(self.HEBREW, [item["translation"] for item in vocabulary])

    def test_hebrew_learner_still_resolves_hebrew_targets(self):
        vocabulary = get_vocabulary_with_translations(
            self.TARGETS, learning_lang_id=2, preferred_lang_id=1
        )
        self.assertEqual(
            self.HEBREW,
            [strip_nikkud(item["word"]) for item in vocabulary],
        )
        self.assertEqual(self.ENGLISH, [item["translation"] for item in vocabulary])

    def test_no_target_falls_back_to_an_id_placeholder(self):
        for learning, preferred in ((1, 2), (2, 1)):
            vocabulary = get_vocabulary_with_translations(
                self.TARGETS, learning_lang_id=learning, preferred_lang_id=preferred
            )
            for item in vocabulary:
                self.assertNotIn("#", item["word"])
                self.assertNotEqual("?", item["translation"])

    def test_numeric_string_targets_resolve_as_sense_ids(self):
        vocabulary = get_vocabulary_with_translations(
            [str(target) for target in self.TARGETS],
            learning_lang_id=1,
            preferred_lang_id=2,
        )
        self.assertEqual(self.ENGLISH, [item["word"] for item in vocabulary])
        self.assertEqual(self.HEBREW, [item["translation"] for item in vocabulary])

    def test_surface_text_targets_are_not_resolved(self):
        vocabulary = get_vocabulary_with_translations(
            ["garden", "גן"], learning_lang_id=1, preferred_lang_id=2
        )
        self.assertEqual([], vocabulary)

    def test_missing_sense_id_stays_visible_as_placeholder(self):
        vocabulary = get_vocabulary_with_translations(
            [999999, 0, -1], learning_lang_id=1, preferred_lang_id=2
        )
        self.assertEqual(
            [{"word": "#999999", "translation": "?"}],
            vocabulary,
        )


class QuestVocabularyReferenceSchemaTestCase(unittest.TestCase):
    def _minimal_valid_quest(self):
        # Return a minimal quest in the combined per-quest format with locales mapping
        quest = {
            "meta": {
                "schema_version": "2.0.0",
                "generator": "quest_pipeline_v1",
                "generated_at": "2026-05-19T00:00:00",
            },
            "quest_id": "demo_quest",
            "quest_line_id": "demo_line",
            "unlock_cost": 0,
            "allowed_pet_type_ids": [10],
            "locales": {
                "en": {
                    "locale": "en",
                    "theme": "demo",
                    "title": "Demo",
                    "summary": "Demo summary",
                    "episodes": [
                        {
                            "episode_id": "demo_ep_1",
                            "title": "Episode 1",
                            "story_sentences": [
                                {
                                    "id": "s1",
                                    "male": "Story.",
                                    "female": "Story.",
                                }
                            ],
                            "quiz": {
                                "questions": [
                                    {
                                        "type": "multiple_choice",
                                        "prompt": "Choose",
                                        "options": ["a", "b"],
                                        "answer": "a",
                                    }
                                ]
                            },
                        }
                    ],
                }
            },
        }
        # For tests that operate on the locale view shape, expose episodes at the top-level
        quest["episodes"] = quest["locales"]["en"]["episodes"]
        return quest

    def test_vocab_target_ids_accepts_integer_ids(self):
        quest = self._minimal_valid_quest()
        quest["episodes"][0]["vocabulary_target_ids"] = [101, 202, 303]
        errors = validate_quest_content(quest)
        self.assertEqual([], errors)

    def test_vocab_target_ids_rejects_non_integer_values(self):
        quest = self._minimal_valid_quest()
        quest["episodes"][0]["vocabulary_target_ids"] = [101, "bad-id", 303]
        errors = validate_quest_content(quest)
        self.assertTrue(
            any("vocabulary_target_ids" in err for err in errors),
            f"Expected vocabulary_target_ids validation error, got: {errors}",
        )

    def test_vocab_target_ids_rejects_non_positive_or_bool_values(self):
        for invalid in ([0], [-5], [True]):
            with self.subTest(invalid=invalid):
                quest = self._minimal_valid_quest()
                quest["episodes"][0]["vocabulary_target_ids"] = invalid
                errors = validate_quest_content(quest)
                self.assertTrue(
                    any("positive integers" in err for err in errors),
                    f"Expected positive integer validation error, got: {errors}",
                )

    def test_legacy_vocabulary_targets_field_is_rejected(self):
        quest = self._minimal_valid_quest()
        quest["episodes"][0]["vocabulary_targets"] = ["garden"]
        errors = validate_quest_content(quest)
        self.assertTrue(
            any("vocabulary_targets is no longer supported" in err for err in errors),
            f"Expected legacy vocabulary_targets validation error, got: {errors}",
        )

    def test_cloze_requires_sentence_id(self):
        quest = self._minimal_valid_quest()
        quest["episodes"][0]["quiz"]["questions"] = [
            {
                "type": "cloze",
                "answer": "Story",
            }
        ]
        errors = validate_quest_content(quest)
        self.assertTrue(
            any("sentence_id" in err for err in errors),
            f"Expected sentence_id validation error, got: {errors}",
        )

    def test_story_sentence_requires_id(self):
        quest = self._minimal_valid_quest()
        del quest["episodes"][0]["story_sentences"][0]["id"]
        errors = validate_quest_content(quest)
        self.assertTrue(
            any("story_sentences" in err and "id" in err for err in errors),
            f"Expected story sentence id validation error, got: {errors}",
        )

    def test_story_sentence_requires_male_and_female_variants(self):
        quest = self._minimal_valid_quest()
        quest["episodes"][0]["story_sentences"][0] = {
            "id": "s1",
            "neutral": "Story.",
        }
        errors = validate_quest_content(quest)
        self.assertTrue(
            any("male and female" in err for err in errors),
            f"Expected gender variant validation error, got: {errors}",
        )

    def test_cloze_sentence_id_must_exist(self):
        quest = self._minimal_valid_quest()
        quest["episodes"][0]["quiz"]["questions"] = [
            {
                "type": "cloze",
                "answer": "Story",
                "sentence_id": "missing",
            }
        ]
        errors = validate_quest_content(quest)
        self.assertTrue(
            any("sentence_id not found" in err for err in errors),
            f"Expected sentence_id not found validation error, got: {errors}",
        )


if __name__ == "__main__":
    unittest.main()
