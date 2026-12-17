# Legacy vocabulary archives

This directory preserves retired vocabulary assets and tooling from the
legend/lemma vocabulary cutover. Nothing here is loaded by the Flask app, the
worker, or the test suite.

Removed from the active tree on 2026-12-16 as part of the vocabulary cutover
cleanup:

| Archived path | Former location | Reason |
| --- | --- | --- |
| `schema.sql` | repository root | Pre-lemma database schema; `schema_current.sql` is the canonical schema. |
| `tools/archive_legacy_tables.py` | `scripts/archive_legacy_tables.py` | One-off script that renamed and backed up legacy vocabulary tables. |
| `tools/migrate_story_text_to_sentences.py` | `scripts/migrate_story_text_to_sentences.py` | One-off in-place migration for the retired `story_text` quest format. |
| `backups/legacy_word_set_words_old_20260506T023633Z.csv` | `backups/` | Exported rows from the retired `word_set_words_old` table. |
| `backups/legacy_word_translation_old_20260506T023633Z.csv` | `backups/` | Exported rows from the retired `word_translation_old` table. |
| `backups/legacy_words_old_20260506T023633Z.csv` | `backups/` | Exported rows from the retired `words_old` table. |

Runtime cleanup recorded in the same change:

- Removed the `VOCAB_CANONICAL_ENABLED` feature flag, schema-detection helper,
  and legacy word/lemma ID compatibility resolver from `helpers.py`.
- Made `get_word_translation()` read canonical senses and translation links
  only; `record_words_learned()` writes `words_learned.sense_id` only.
- Removed the legacy `words`/`word_translation` query fallback, the
  `word_sets.set_name_word_id` insert, and the legacy `word_id` parameter
  fallback from admin set routes.
- Removed surface-text vocabulary target matching and `vocabulary_targets`
  read fallbacks from `quest_content.py`, the Flask routes, and the episode
  template; runtime quests use positive canonical `vocabulary_target_ids`.
- Stopped emitting the legacy `vocabulary_targets` field when publishing
  quest content.
- Removed legacy-only columns from `schema_current.sql`:
  `lemma.legacy_word_id`, `word_sets.set_name_word_id`,
  `words_learned.word`, and the obsolete `word_images` table.
- Updated `migration_report.py` so its canonical validation queries no longer
  reference the retired `words_learned.word` column.

Deliberately retained:

- `migrations/` remains as the historical migration sequence, as documented in
  `docs/phase2-db-test-ci-plan.md`; the app does not replay it on startup.
- `questgen/migration.py` and the `questgen migrate-content` command remain as
  an offline importer for the archived legacy quest files in
  `docs/archive/legacy-quests/`. The runtime never reads that legacy input.
- Existing local SQLite databases may still contain retired tables or extra
  legacy columns. Runtime SQL reads and writes only canonical columns, so no
  destructive database reset is required.
- `backups/starter_vocab_selected_import_ready.csv` is a current import-ready
  starter asset, not a legacy table backup, and remains in `backups/`.

See `docs/quest-vocabulary-cutover-plan.md` for the cutover checklist and
`docs/vocabulary-lifecycle.md` for the canonical vocabulary model.
