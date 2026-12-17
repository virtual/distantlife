# Quest Authoring Implementation Plan

**Status:** Phases 11–13 implemented; the migrated quest lines (`garden-adventure`, `counting-cerberus`, and `hungry-faun`) are reviewed, approved, and published. Cleanup complete.
**Date:** 2026-12-16
**Design reference:** [Quest Authoring Pipeline](quest-authoring-pipeline.md)

## 1. How to Use This Plan

This document is the working implementation outline for the quest authoring pipeline. It is intentionally split into phases so each phase can be reviewed, tested, and committed independently.

Rules:

- Do not start Phase 1 until this outline is committed.
- Each phase should land with its tests and documentation updates.
- Do not change runtime quest behavior until the publish and migration phases are ready.
- Keep `content/` as the authoring source and `quests/` as the published artifact.
- Never hand-edit `quests/` once the publish pipeline is live.

## 2. Phase Overview

| Phase | Name | Outcome | Depends on |
|---|---|---|---|
| 0 | Documentation and decisions | Design and plan are committed | — |
| 1 | Bootstrap and doctor | `questgen` package, config, dependencies, Ollama setup, fake client | 0 |
| 2 | Content schema and store | Pydantic models, atomic JSON writes, content hashes, fixtures | 1 |
| 3 | English generation | A2 English drafts with validation and review-ready output | 2 |
| 4 | Hebrew translation | 1:1 Hebrew rows with stale tracking and character-map rules | 3 |
| 5 | Summaries | English and Hebrew summaries generated from approved stories | 4 |
| 6 | Quiz generation | Draft quizzes for all supported types | 4 |
| 7 | Worker and job queue | Background jobs with progress, locking, and recovery | 1, 3 |
| 8 | Admin UI | Line, episode, review, quiz, vocabulary, and job screens | 2, 3, 4, 5, 6, 7 |
| 9 | Publish pipeline | Validated `content/` to `quests/` export with snapshots | 8 |
| 10 | Progression and board | 85% pass rule, 24-hour cooldown, animal-grouped board | 9 |
| 11 | Gender migration | Remove `neutral` from content, pets, runtime, and UI | 2, 9 |
| 12 | Content migration | Import legacy content, regenerate quizzes, archive old assets | 9, 11 |
| 13 | Runtime integration and cleanup | Runtime reads new JSON, tests/docs updated, notebook removed | 12 |

## 3. Phase 0 — Documentation and Decisions

**Goal:** Capture the settled design and implementation outline in git before touching the app.

Deliverables:

- [x] `docs/quest-authoring-pipeline.md`
- [x] `docs/quest-authoring-implementation-plan.md`
- [x] `.local/questgen-dev-setup.md` (not committed)

Acceptance criteria:

- The design document covers content layout, workflow, gender, vocabulary, summaries, quizzes, progression, generation, validation, migration, and risks.
- The implementation plan lists phases, deliverables, and acceptance criteria.
- The working tree contains no application code changes.

## 4. Phase 1 — Bootstrap and Doctor

**Goal:** Create the standalone `questgen` package and make the local model environment verifiable with one command.

Deliverables:

- [x] `questgen/` package skeleton with `__init__.py`, `cli.py`, `config.py`, `client.py`, `schemas.py`, `store.py`, `validate.py`.
- [x] `questgen.toml` with provider, model roles, generation defaults, and paths.
- [x] `scripts/questgen` wrapper that runs `.venv/bin/python -m questgen`.
- [x] `scripts/ollama-setup.sh` that checks Ollama, GPU visibility, and pulls the initial models.
- [x] `questgen doctor` command.
- [x] `pydantic` and `tenacity` added to `requirements.txt`.
- [x] Fake LLM client for tests.
- [x] First unit tests for config loading and doctor checks.

Acceptance criteria:

- `scripts/questgen doctor` reports Ollama reachability, model presence, GPU visibility, writable directories, and database access.
- `scripts/questgen doctor --offline` passes without a model server for CI.
- Tests run without a GPU or a live Ollama instance.
- No Flask routes or runtime quest code are changed.

Tests:

- config parsing and environment overrides
- doctor output with a mocked Ollama endpoint
- fake client returns schema-valid fixture data

## 5. Phase 2 — Content Schema and Store

**Goal:** Define the authoring JSON contract and safe read/write primitives.

Deliverables:

- [x] Pydantic models for line, episode, sentence, variants, targets, characters, review state, generation metadata, and per-locale quiz.
- [x] JSON Schema generation from the Pydantic models.
- [x] Atomic write helper: temp file + rename.
- [x] Content hash/version helper for stale-save detection.
- [x] Per-episode lock helper.
- [x] Fixtures for a minimal line with two episodes.
- [x] `questgen content validate <line>` command.
- [x] Tests for round-trip serialization, hash changes, and atomic writes.

Commands:

```bash
scripts/questgen content validate tests/fixtures/questgen/content/quest-lines/garden-adventure
scripts/questgen content validate tests/fixtures/questgen/content/quest-lines/garden-adventure --json
scripts/questgen content schema --output content/schemas
```

Acceptance criteria:

- A valid fixture line round-trips through load/save without data loss.
- Invalid content produces readable validation errors with field paths.
- Writes are atomic and do not leave partial JSON on failure.
- Hash changes when any authoring field changes.

Tests:

- valid and invalid fixtures
- unknown field rejection or preservation policy
- concurrent-save rejection using hashes
- atomic write failure simulation

## 6. Phase 3 — English Generation

**Goal:** Turn an English storyline and selected targets into reviewable A2 sentence drafts.

Deliverables:

- [x] `prompts/english_generate.j2`.
- [x] `tasks/english.py` with structured output and retry handling.
- [x] Target vocabulary resolution from the vocabulary database.
- [x] Character-map prompt injection.
- [x] Sentence length, empty-row, and target coverage checks.
- [x] `wordfreq` rarity warnings for English.
- [x] `questgen english generate <line>/<episode> [--dry-run]`.
- [x] `questgen english validate <line>/<episode>`.
- [x] Tests with the fake client and a golden prompt snapshot.

Commands:

```bash
scripts/questgen english generate garden-adventure/ep01 --dry-run
scripts/questgen english generate garden-adventure/ep01 --force
scripts/questgen english validate garden-adventure/ep01
scripts/questgen english validate garden-adventure/ep01 --json
```

Acceptance criteria:

- `--dry-run` prints the rendered prompt and does not call a model.
- Generated output is written as draft English rows with stable keys.
- Invalid model output is retried with the validation error appended.
- A failed generation leaves the existing episode JSON unchanged.
- Validation reports missing targets and out-of-vocabulary warnings.

Tests:

- schema-valid and schema-invalid model responses
- retry on invalid JSON
- target coverage pass/fail
- sentence count and empty-row checks
- prompt rendering snapshot

## 7. Phase 4 — Hebrew Translation

**Goal:** Translate approved English sentences one at a time into Hebrew with 1:1 alignment.

Deliverables:

- [x] `prompts/hebrew_translate.j2`.
- [x] `tasks/hebrew.py` with per-sentence calls.
- [x] Stale tracking when English changes.
- [x] Character-map and supporting-character rules in the prompt.
- [x] Hebrew-only validation: no Latin letters, no transliteration, no parenthetical glosses.
- [x] Target coverage validation in Hebrew.
- [x] `questgen hebrew translate <line>/<episode> [--stale-only]`.
- [x] `questgen hebrew validate <line>/<episode>`.
- [x] Tests for alignment, stale handling, and Hebrew-only checks.

Commands:

```bash
scripts/questgen hebrew translate garden-adventure/ep01 --stale-only
scripts/questgen hebrew translate garden-adventure/ep01
scripts/questgen hebrew validate garden-adventure/ep01
scripts/questgen hebrew validate garden-adventure/ep01 --json
```

Acceptance criteria:

- Translation is refused unless English is approved.
- Sentence keys are preserved exactly.
- Only missing or stale rows are translated with `--stale-only`.
- Hebrew output contains no Latin characters.
- Reordering sentences does not require retranslation.

Tests:

- per-sentence alignment
- stale-only selection
- Latin-character rejection
- target coverage in Hebrew
- refusal when English is not approved

## 8. Phase 5 — Summaries

**Goal:** Generate summaries from the approved story in each language.

Deliverables:

- [x] `prompts/summary_generate.j2`.
- [x] `tasks/summary.py`.
- [x] English summary from approved English sentences.
- [x] Hebrew summary from approved Hebrew sentences.
- [x] Hebrew-only output validation.
- [x] Stale detection on text or order changes.
- [x] `questgen summary generate <line>`.
- [x] `questgen summary validate <line>`.
- [x] Tests for language isolation and stale detection.

Commands:

```bash
scripts/questgen summary generate garden-adventure --locale en
scripts/questgen summary generate garden-adventure --locale both
scripts/questgen summary validate garden-adventure
scripts/questgen summary validate garden-adventure --json
```

Summaries may keep the literal `{{pet_name}}` token in either locale; the
runtime replaces it per pet. Language checks ignore that token.

Acceptance criteria:

- The English summary never uses Hebrew text.
- The Hebrew summary contains no English, Latin letters, parentheses, or glosses.
- Any episode edit or reorder marks the summary stale.
- The admin can edit a summary manually and approve it.

Tests:

- English-only and Hebrew-only fixtures
- mixed-language rejection
- stale propagation
- summary length warning

## 9. Phase 6 — Quiz Generation

**Goal:** Generate draft quizzes per learning locale for all supported question types and validate them.

Deliverables:

- [x] `prompts/quiz_generate.j2`.
- [x] `tasks/quiz.py`.
- [x] Per-locale quiz generation for English and Hebrew.
- [x] Support for `cloze`, `multiple_choice`, `definition`, `reorder`, and
  `count_sequence`.
- [x] Target 10–12 questions, require at least 8 valid, and top up short valid
  drafts from the story (reusing sentences across types is allowed).
- [x] Cross-language definition questions built from target vocabulary.
- [x] Sentence-building step configuration.
- [x] Stable sentence-key references.
- [x] Answer-in-sentence validation for cloze.
- [x] `questgen quiz generate <line>/<episode> [--locale en|he]`.
- [x] `questgen quiz validate <line>/<episode>`.
- [x] Tests for each question type and invalid references.

Commands:

```bash
scripts/questgen quiz generate garden-adventure/ep01 --locale en
scripts/questgen quiz generate garden-adventure/ep01 --locale both --building-steps 4
scripts/questgen quiz validate garden-adventure/ep01 --locale en
scripts/questgen quiz validate garden-adventure/ep01 --json
```

Each locale's quiz stores its own `sentence_building_steps` count for the
runtime sentence-building steps. Missing required question types are warnings,
so manually trimmed quizzes remain valid.

Acceptance criteria:

- Generated questions validate against the existing runtime shape.
- Each learning locale has its own validated quiz draft.
- Cloze questions reference existing sentence keys.
- Reorder questions have a complete 1..N correct order.
- Multiple-choice answers are present in the options.
- Quiz generation is refused until English and Hebrew are approved.

Tests:

- each question type
- missing sentence key
- answer not in sentence
- invalid reorder order
- quiz approval gate

## 10. Phase 7 — Worker and Job Queue

**Goal:** Run generation as a background job with progress, locking, and recovery.

Deliverables:

- [x] SQLite `quest_generation_jobs` table and migration.
- [x] Job states: queued, running, done, failed, cancelled.
- [x] One active job per episode.
- [x] Progress events and error messages.
- [x] Worker loop with graceful shutdown.
- [x] Stale-job recovery on startup.
- [x] `questgen worker` command.
- [x] Tests for queue claiming, locking, and recovery.

Acceptance criteria:

- A second job for the same episode is rejected while one is active.
- Progress survives navigation and app restart.
- A crashed job is marked failed or retried without corrupting content.
- The worker can run alongside Flask in development.

Tests:

- claim and complete
- duplicate job rejection
- crash recovery
- cancellation
- concurrency limit

Commands:

```bash
scripts/questgen worker                  # run until SIGINT/SIGTERM
scripts/questgen worker --once          # process at most one queued job
scripts/questgen worker --poll-interval 2 --concurrency 1
scripts/questgen worker --stale-after 600
```

The queue lives in the application SQLite database
(`quest_generation_jobs`). A partial unique index allows one queued or
running job per episode; line summary jobs use `<line>/line` as their scope.
Workers claim jobs with `BEGIN IMMEDIATE`, record a heartbeat as they make
progress, and fail a running job whose heartbeat is older than
`--stale-after` seconds. Generation never writes content directly: a job
saves its episode or line only after the whole task succeeds, so a failed or
cancelled job leaves the authoring tree untouched. A running job observes a
cancellation request before dispatch and again before saving.

Implemented in:

- `questgen/jobs.py` — schema, enqueue, claim, heartbeat, cancel, recovery.
- `questgen/worker.py` — dispatch for English, Hebrew, summary, and quiz jobs.
- `migrations/006_quest_generation_jobs.sql` and `schema_current.sql`.
- `tests/test_questgen_jobs.py` and `tests/test_questgen_worker.py`.

## 11. Phase 8 — Admin UI

**Goal:** Provide the authoring and review surfaces.

Deliverables:

- [x] Admin quest line list grouped by animal.
- [x] Line editor: animal, theme, level, unlock cost, titles, summaries, episode order.
- [x] Episode editor: storyline, character map, targets, English review, Hebrew review, quiz.
- [x] English review table with add/delete/reorder, target pins, regenerate, and approve.
- [x] Hebrew review table with stale badges, retranslate changed, and approve.
- [x] Quiz editor per learning locale with generate, edit, validate, and approve.
- [x] Vocabulary review queue.
- [x] Job status page with polling.
- [x] Publish screen with validation results and preview.
- [x] Admin-only access checks, CSRF, and path-safe IDs.
- [x] Route and template tests.

Acceptance criteria:

- An admin can take a line from storyline to approved English to approved Hebrew without editing files.
- Hard validation errors disable approval.
- Stale Hebrew rows are visibly marked.
- A running job locks the episode editor.
- Unauthorized users cannot access authoring routes.

Tests:

- route authorization
- form validation
- approval gate behavior
- stale badge rendering
- job polling endpoint

## 12. Phase 9 — Publish Pipeline

**Goal:** Export approved content into the existing runtime JSON shape.

Deliverables:

- [x] `publish.py` that assembles the runtime shape.
- [x] Authoring-only field stripping.
- [x] Per-locale quiz export into the runtime shape.
- [x] Full-line validation before publish.
- [x] Atomic write to `quests/<quest-id>/<quest-id>.json`.
- [x] Publish snapshot before overwrite.
- [x] Episode order lock after publish.
- [x] Append-only new episodes for published lines.
- [x] `questgen publish <line>`.
- [x] Tests for assembly, stripping, gates, and order locking.

Acceptance criteria:

- Published JSON passes `validate_quest_content`.
- `meta.generator == "quest_pipeline_v1"` and `meta.generated_at` are present.
- No authoring fields leak into `quests/`.
- Publishing is blocked when any gate fails.
- Reordering a published line requires an explicit unpublish/republish action.

Tests:

- golden published JSON
- each publish gate
- snapshot creation
- order lock enforcement
- append-only episode addition

## 13. Phase 10 — Progression and Board

**Goal:** Keep quizzes as the completion mechanism and add the daily unlock gate.

Deliverables:

- [x] `user_quest_progress` table and migration.
- [x] Pass threshold configuration, default 85%.
- [x] Record completion only on a passing attempt.
- [x] 24-hour `next_unlock_at` per quest line.
- [x] Admin bypass.
- [x] Board grouping by animal with progress and countdown.
- [x] Episode page "unlocks in ..." state.
- [x] Tests for pass/fail, cooldown, and no accumulation.

Acceptance criteria:

- A failed quiz does not complete the episode or start the cooldown.
- A passing quiz records completion and starts a 24-hour cooldown.
- Retaking a passed quiz does not reset the cooldown.
- Each line has an independent cooldown.
- The first episode is immediately available.

Tests:

- pass and fail thresholds
- cooldown boundary
- retake behavior
- independent lines
- admin bypass
- board progress rendering

Implementation notes:

- `QUEST_PASS_THRESHOLD` (default `0.85`) and `QUEST_UNLOCK_COOLDOWN_HOURS` (default `24`) are read once at application startup.
- Authoring `line.json` and episode files accept an optional `pass_threshold` in `0..1`. Publishing exports it only when set; the runtime resolves episode override, then line, then the app default.
- A passing attempt calls `record_quest_episode_completion`, which stores `next_unlock_at` per `(user_id, quest_line_id)`. Retakes of a completed episode never move the cooldown.
- `get_episode_unlock_state` gates episode and quiz routes. Completed episodes stay replayable while a cooldown is active, and admins bypass progression gates for previews.

## 14. Phase 11 — Gender Migration

**Goal:** Remove `neutral` everywhere and migrate existing pet data.

Deliverables:

- [x] Content schema requires `male` and `female` only.
- [x] `quest_content.py` uses `_has_gender_variants()` and male/female resolution.
- [x] `application.py` and `helpers.py` use `normalize_pet_gender()`.
- [x] `schema_current.sql` updated.
- [x] Migration assigns existing neutral pets deterministically.
- [x] UI removes the genderless icon and unknown label.
- [x] Tests updated from neutral fallback to male/female behavior.
- [x] Migration report lists changed pets.

Acceptance criteria:

- No new or migrated content contains `neutral`.
- Existing neutral pets receive a valid gender.
- Runtime resolution never returns `neutral`.
- All tests pass after the migration.

Tests:

- content validation rejects `neutral`
- runtime resolution for both genders
- pet migration determinism
- UI rendering for male and female

Implementation notes:

- Runtime validation requires non-empty `male` and `female` variants and ignores legacy `neutral` keys, so already-published quests remain valid until Phase 12 drops them.
- `normalize_pet_gender()` falls back to `male` and logs a warning for corrupt values; labels and icons only render male or female.
- `migrations/008_pet_gender_backfill.sql` backfills existing databases using `pet_types.default_gender` first, then even-ID-means-`female` parity.
- `scripts/migrate_pet_gender.py` applies the same rule, supports `--dry-run`, and can write the per-pet change report as JSON with `--report`.

## 15. Phase 12 — Content Migration

**Goal:** Import existing content into `content/`, regenerate quizzes, and archive legacy assets.

Deliverables:

- [x] Migration command that reads `quests/` and writes `content/`.
- [x] Legacy quest mapping: `garden_adventure` (Faun), `counting_cerberus` (Cerberus), `hungry_faun` (Faun).
- [x] Incomplete `hungry_carrot` handled or skipped with a report.
- [x] Existing quiz questions dropped.
- [x] New quiz drafts generated from migrated stories.
- [x] Mixed-language Hebrew summaries marked stale.
- [x] Unresolved vocabulary targets reported and drafted.
- [x] Notebook generation assets archived after verification.
- [x] Legacy `quests/en/` and `quests/he/` archived after verifying the runtime no longer loads them.
- [x] Migration report committed under `docs/` or `.local/` as appropriate.

Acceptance criteria:

- Every migrated line has a valid `line.json` and ordered episodes.
- Imported content is in `review`, not automatically approved.
- No legacy quiz questions remain in authoring content.
- The migration is idempotent and can be re-run safely.
- The old published `quests/` content remains until the new line is republished.

Tests:

- fixture migration
- idempotency
- unresolved target reporting
- stale summary marking
- quiz regeneration

Implementation notes:

- `questgen migrate-content` reads the legacy `quests/` tree and writes `content/quest-lines/<line-id>/line.json` plus ordered episode files. It never modifies the published `quests/` JSON.
- Combined locale files (`locales`) and per-locale files are merged into one line; nested per-episode assets are ignored.
- Migrated episodes are written with `review.english` / `review.hebrew` set to `reviewed` (or `stale` for partial Hebrew) and `review.publish` set to `draft`; summaries are never approved automatically.
- Legacy quiz questions are discarded. Deterministic quiz drafts are built from the migrated sentences for each locale that has story text.
- The offline migration importer prefers explicit `vocabulary_target_ids`, then Hebrew surface forms, then English surface forms from archived legacy input. Unresolved forms are inserted as `draft` lemmas by default; use `--no-draft-vocabulary` to report only. The report lists every target whose sense is not published, with `state` and a `created` flag for lemmas added by that run. Runtime quest loading no longer accepts surface-form targets.
- `neutral` is dropped. Sentences with only a neutral variant copy it to male and female and are flagged in the report.
- Re-running without `--force` skips lines whose content already exists; `--force` rewrites identical content for the same inputs. Draft lemmas are reused instead of duplicated.
- The default report path is `docs/quest-migration-report.json`. Archive candidates are listed but not deleted; archiving stays deferred until the migrated lines are reviewed and republished.
- `hungry_carrot` is reported as skipped because only incomplete notebook content exists.

## 16. Phase 13 — Runtime Integration and Cleanup

**Goal:** Point the app at the new content, verify the learner experience, and remove obsolete tooling.

Deliverables:

- [x] Runtime loads published JSON through `quest_content.py` unchanged.
- [x] Quiz links hidden when an episode has no questions.
- [x] Board grouped by animal with progress.
- [x] Episode unlock messaging.
- [x] Admin preview of unpublished content.
- [x] Notebook archived or removed.
- [x] Old generation docs updated.
- [x] Full test suite green.
- [x] Deployment notes for writable `content/` and `quests/`.

Acceptance criteria:

- A learner can play a migrated line end to end.
- A failed quiz does not unlock the next episode.
- A passing quiz starts the cooldown.
- The board shows correct progress and countdown.
- No runtime code reads authoring-only fields.
- The notebook is no longer part of the workflow.

Tests:

- end-to-end quest route test
- quiz completion and unlock test
- board rendering test
- published JSON validation test
- full suite

## 17. Cross-Cutting Work

### Configuration

- `questgen.toml` for provider, models, generation defaults, and paths.
- Environment overrides for model names and base URLs.
- No secrets in committed files.

### Security

- Admin-only routes.
- CSRF protection on all authoring forms.
- Path-safe IDs.
- Atomic writes.
- Escaped output.
- Prompt-injection awareness.

### Observability

- Job status and errors in SQLite.
- Raw model responses in `.local/questgen/runs/`.
- Generation metadata in content JSON.
- Structured logs for worker and CLI.

### Git Workflow

- Commit `content/` and `quests/` together when publishing.
- Never hand-edit `quests/`.
- Keep one phase per commit where practical.
- Include tests and docs in the same commit as the phase.

## 18. Test Strategy

- **Unit tests:** schemas, validation, hashing, atomic writes, prompt rendering.
- **Fake LLM tests:** deterministic responses for English, Hebrew, summaries, and quizzes.
- **Integration tests:** CLI commands against fixtures.
- **Route tests:** admin authorization, forms, approval gates, job polling.
- **Migration tests:** legacy fixtures, idempotency, reporting.
- **Eval harness:** optional manual run against local models; not required in CI.
- **No GPU in CI:** all automated tests use the fake client.

## 19. Definition of Done

- [x] Design and implementation docs are committed.
- [x] `questgen doctor` works in the development environment.
- [x] English generation, review, and approval work end to end.
- [x] Hebrew translation, review, and approval work end to end.
- [x] Summaries are generated per language and cannot be mixed.
- [x] Quiz drafts generate and validate for all supported types.
- [x] Publishing produces valid runtime JSON and is fully gated.
- [x] 85% pass rule and 24-hour per-line cooldown work.
- [x] Board groups by animal and shows progress and countdown.
- [x] `neutral` is removed from content, pets, runtime, and UI.
- [x] Legacy content is migrated and old quiz questions are gone.
- [x] The notebook is no longer required.
- [x] Full test suite passes.

## 20. Deferred Items

- Stanza-based Hebrew morphology validation.
- True CEFR difficulty tiers on lemmas.
- Hosted model provider adapter.
- Publish rollback UI.
- Multi-admin concurrent editing.
- Additional animals and quest lines.
- Quiz analytics and adaptive difficulty.

## 21. Open Decisions

- Exact XP amounts for first pass and practice retakes.
- Summary length limits.
- Default quiz question counts per episode.
- Whether the pass threshold override is per line or per episode.
- Whether to expose publish snapshots in the admin UI in the first version.
- Final model defaults after the eval harness runs.
