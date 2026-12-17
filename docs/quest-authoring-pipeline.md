# Quest Authoring Pipeline

**Status:** Implemented; `garden-adventure`, `counting-cerberus`, and `hungry-faun` are migrated, approved, and published
**Date:** 2026-12-07
**Related:** [Quest Vocabulary Cutover Plan](quest-vocabulary-cutover-plan.md), [Vocabulary Expansion Plan](vocabulary-expansion-plan.md), [Admin Vocabulary UI Spec](admin-vocabulary-ui-spec.md), [Quiz Refactoring Requirements](quiz_refactoring_requirements.md)

## 1. Purpose

Replace the current Jupyter/Ollama quest-generation notebook with an admin-driven, JSON-first authoring pipeline.

The pipeline must:

- Tie each quest line to exactly one animal.
- Let an admin write an English storyline and select target vocabulary from the database.
- Generate A2-level English sentences, then let the admin review and edit them.
- Translate the approved English into Hebrew one sentence at a time, with 1:1 alignment.
- Enforce the selected database vocabulary in both languages.
- Create missing target vocabulary as drafts and block publishing until those drafts are published.
- Generate the English summary from the English story and the Hebrew summary from the Hebrew story.
- Keep the existing quiz types and use quiz completion for progression.
- Keep published quest content in the existing runtime JSON format so the Flask app can read it unchanged.

The Flask application remains the learner-facing app and the admin UI. Generation is moved out of Flask request handlers and out of Jupyter into a standalone `questgen` CLI plus a background worker.

## 2. Goals and Non-Goals

### Goals

- Author quest lines and episodes entirely in the admin web UI.
- Keep authoring content in git-tracked JSON files.
- Keep published runtime content in git-tracked JSON files.
- Make generation observable, resumable, and testable without a GPU.
- Use a local model server by default, with a provider adapter for hosted models.
- Enforce stable sentence identity so reordering never breaks English/Hebrew alignment.
- Keep the existing quiz question types: `cloze`, `multiple_choice`, `definition`, `reorder`, `count_sequence`, plus generated sentence-building steps.
- Gate episode progression behind a passing quiz and a 24-hour per-line cooldown.
- Group the quest board by animal and show series progress.

### Non-Goals

- Preserving existing quest IDs, quiz content, or user progress.
- Migrating existing quiz questions; they will be regenerated from the migrated stories.
- True CEFR certification. A2 is enforced by prompt, length checks, target coverage, and warnings.
- Stanza-grade Hebrew morphology in the first version.
- Replacing Flask.
- Multi-admin concurrent editing beyond per-episode job locks.
- Automatic publishing without admin review.

## 3. Settled Decisions

| Area | Decision |
|---|---|
| Authoring surface | Admin web UI |
| Content source of truth | JSON files in `content/` |
| Runtime source | Published JSON in `quests/` |
| Git | Commit both `content/` and `quests/` |
| Hierarchy | Quest line = one animal = one board entry; ordered episodes inside |
| Vocabulary references | Canonical sense IDs from the vocabulary database |
| Missing vocabulary | Create a draft, use it for generation, block publish until published |
| English flow | Generate A2 sentences, then admin review/edit/add/delete/reorder, then approve |
| Hebrew flow | Translate approved English 1:1, then admin review/edit, then approve |
| English summary | Generated from the approved English story |
| Hebrew summary | Generated from the approved Hebrew story |
| Gender | Only `male` and `female`; variants represent the pet's grammatical gender |
| Supporting characters | Keep their own fixed genders; do not globally swap pronouns |
| A2 checks | Prompt instructions, sentence length, target coverage, out-of-vocabulary warnings |
| Quizzes | Keep all existing types; generate drafts from story and vocabulary; admin edits |
| Quiz pass rule | Configurable threshold, default 85%; retakes allowed |
| Progression | Previous episode complete + 24-hour cooldown per quest line |
| Board | Group by animal; show progress, next episode, and next unlock countdown |
| Published order | Locked; new episodes may be appended; reordering requires unpublish/republish |
| Generation execution | Background job with polling |
| Generation runtime | Ollama in WSL2; local by default, optional hosted adapter |
| Generation code | Standalone `questgen` package with CLI and worker |
| Dependencies | `pydantic` and `tenacity`; `requests` remains the HTTP client |
| IDs | Immutable after creation |

## 4. Current State and Motivation

The legacy notebook (archived at
`docs/archive/legacy-notebook/generate-story.ipynb`) has several problems:

- It calls `ollama.generate` with `llama3.1` and never reads the SQLite vocabulary database.
- It contains invalid Python (`"vocabulary_targets" =`).
- It relies on notebook globals and has no schema validation.
- It duplicates the English summary into the Hebrew locale.
- It builds one-off episode quests rather than a coherent series.
- It uses string replacement for gender variants.
- It has no review gate between English generation and Hebrew translation.

Before the authoring cutover, the runtime (`quest_content.py`) supported the combined quest shape and the quiz types, but:

- It resolved gender variants through a `male`/`female` fallback.
- It accepted sense IDs, lemma IDs, legacy IDs, and surface text for vocabulary targets.
- It always rendered quiz links even when an episode has no questions.
- It did not know about authoring state, target coverage, or publish gates.

Vocabulary cutover cleanup has since removed the legacy ID, surface-text, and
compatibility paths; runtime quests now use canonical sense IDs only.

The migration is complete. The legacy lines were moved to canonical dash-case
IDs, and the old underscore runtime files have been removed:

- `garden_adventure` → `garden-adventure` (Faun)
- `counting_cerberus` → `counting-cerberus` (Cerberus)
- `hungry_faun` → `hungry-faun` (Faun)
- `hungry_carrot` was incomplete and skipped with a report

The mixed-language `garden_adventure` Hebrew summary was regenerated from the
Hebrew story.

## 5. Content Hierarchy and File Layout

```text
content/
  quest-lines/
    garden-adventure/
      line.json
      episodes/
        garden-adventure-ep01.json
        garden-adventure-ep02.json

quests/
  garden-adventure/
    garden-adventure.json
```

- `content/` is the editable authoring tree. It contains drafts, review state, targets, generation metadata, and per-language sentences.
- `quests/` is the published runtime tree. It contains only the shape the Flask app already consumes.
- SQLite is used only for background jobs, edit locks, and optional publish snapshots. Quest content is not stored in SQLite.
- New paths use dash-case. Legacy underscore IDs are ignored, so they never
  appear as duplicate entries on the quest board.
- `quest_line_id`, `episode_id`, and sentence keys are immutable after creation.

### 5.1 Line JSON

```json
{
  "schema_version": "1.0.0",
  "quest_line_id": "garden-adventure",
  "pet_type_id": 10,
  "theme": "vegetables",
  "level": "A2",
  "unlock_cost": 50,
  "pass_threshold": 0.85,
  "episode_order": [
    "garden-adventure-ep01",
    "garden-adventure-ep02"
  ],
  "locales": {
    "en": {
      "title": "Faun's Gardening Day",
      "summary": "..."
    },
    "he": {
      "title": "יום הגינון של פאון",
      "summary": "..."
    }
  },
  "review": {
    "summary": "approved",
    "publish": "draft"
  },
  "generation": {
    "model": "aya-expanse:8b",
    "prompt_version": "summary-v1",
    "generated_at": "2026-12-07T12:00:00Z"
  }
}
```

`episode_order` is the authoritative published order. Episode files do not duplicate an order field. Appending a new episode appends to this array; reordering an already-published line requires an explicit unpublish/republish action.

### 5.2 Episode JSON

```json
{
  "schema_version": "1.0.0",
  "episode_id": "garden-adventure-ep01",
  "title": {
    "en": "The Empty Basket",
    "he": "הסל הריק"
  },
  "storyline_en": "Faun is hungry for a sweet carrot. He takes a basket to the garden, plants a seed, waters it, and pulls out a carrot.",
  "characters": [
    {"name": "{{pet_name}}", "role": "pet"},
    {"name": "the old man", "role": "supporting", "gender": "male"}
  ],
  "targets": [
    {"sense_id": 136, "sentence_key": null},
    {"sense_id": 140, "sentence_key": "s2"}
  ],
  "sentences": [
    {
      "key": "s1",
      "variants": {
        "en": {
          "male": "He was very hungry.",
          "female": "She was very hungry."
        },
        "he": {
          "male": "הוא היה רעב מאוד.",
          "female": "היא הייתה רעבה מאוד."
        }
      },
      "hebrew_stale": false
    }
  ],
  "quizzes": {
    "en": {
      "questions": [
        {
          "type": "cloze",
          "sentence_id": "s3",
          "prompt": {
            "male": "He planted a ____ in the dirt.",
            "female": "She planted a ____ in the dirt."
          },
          "answer": "seed",
          "accepted_answers": ["seed"]
        }
      ]
    },
    "he": {
      "questions": []
    }
  },
  "review": {
    "english": "approved",
    "hebrew": "generated",
    "quiz": {
      "en": "draft",
      "he": "draft"
    }
  },
  "generation": {
    "model": "qwen3:8b",
    "prompt_version": "english-v1",
    "temperature": 0.2,
    "seed": 42,
    "model_digest": "...",
    "generated_at": "2026-12-07T12:00:00Z"
  }
}
```

Notes:

- `storyline_en` and `characters` are authoring-only fields and are stripped on publish.
- `targets` are authoring-only and are stripped on publish.
- `review`, `generation`, and `hebrew_stale` are authoring-only and are stripped on publish.
- The quiz lives per locale in both authoring and runtime. The authoring editor presents one quiz tab per learning locale.
- `prompt` in quiz questions may be a string or a gendered object, matching the current runtime.

### 5.3 Published Runtime JSON

Publishing assembles the existing runtime shape:

```json
{
  "meta": {
    "schema_version": "2.0.0",
    "generator": "quest_pipeline_v1",
    "generated_at": "2026-12-07T12:00:00Z"
  },
  "quest_id": "garden-adventure",
  "quest_line_id": "garden-adventure",
  "unlock_cost": 50,
  "pass_threshold": 0.85,
  "allowed_pet_type_ids": [10],
  "locales": {
    "en": {
      "locale": "en",
      "theme": "vegetables",
      "title": "Faun's Gardening Day",
      "summary": "...",
      "episodes": [
        {
          "episode_id": "garden-adventure-ep01",
          "title": "The Empty Basket",
          "story_sentences": [
            {
              "id": "s1",
              "male": "He was very hungry.",
              "female": "She was very hungry."
            }
          ],
          "quiz": {
            "questions": [
              {
                "type": "cloze",
                "sentence_id": "s3",
                "prompt": {
                  "male": "He planted a ____ in the dirt.",
                  "female": "She planted a ____ in the dirt."
                },
                "answer": "seed",
                "options": ["seed", "basket", "garden", "carrot"]
              }
            ]
          },
          "vocabulary_target_ids": []
        }
      ]
    },
    "he": {
      "locale": "he",
      "theme": "vegetables",
      "title": "יום הגינון של פאון",
      "summary": "...",
      "episodes": []
    }
  }
}
```

The runtime validator requires `meta.generator == "quest_pipeline_v1"` and `meta.generated_at`. Keep both for compatibility. `pass_threshold` is optional at the line and episode levels; when set on an episode it overrides the line value, which overrides the app default.

## 6. Authoring Workflow

```text
1. Author writes storyline_en + selects target vocabulary
2. Generate English A2 sentences        -> draft English rows
3. Review/edit/add/delete/reorder       -> English review screen
4. Approve English                      -> locked English baseline
5. Translate to Hebrew 1:1              -> draft Hebrew rows
6. Review/edit Hebrew                   -> Hebrew review screen
7. Approve Hebrew
8. Generate summaries from approved stories
9. Review summaries
10. Generate and review quiz
11. Publish
```

Hebrew translation is disabled until English is approved. Publishing is disabled until both languages, summaries, and the quiz are approved and target vocabulary is published.

### 6.1 English Review Screen

After generation, the episode editor shows one row per sentence:

```text
[≡] s1  [Edit]
    Male:    He walked to the garden.
    Female:  She walked to the garden.
    Targets: garden ✓
```

Each row supports:

- inline editing of the male and female variants
- add a sentence before or after
- delete a sentence
- drag-and-drop reorder, plus up/down buttons
- assign or remove target vocabulary
- regenerate only this sentence
- regenerate all sentences
- discard the generated draft

The screen shows:

- target words used / missing
- sentence count
- out-of-vocabulary warnings
- empty rows
- whether a sentence is pinned to a target
- a "show differences" toggle that highlights exactly what changed between male and female

"Approve English" is disabled while there are hard errors.

### 6.2 Stable Sentence Identity

Do not renumber sentences on reorder. Give each sentence a stable key such as `s1`, `s2`, and use array order for display order.

Consequences:

- Reordering does not break Hebrew alignment.
- Reordering does not require retranslation.
- Target pins stay attached to the sentence.
- Quiz questions can reference stable sentence keys.
- New sentences get a new key (`s7`, `s8`, ...). Deleted keys are not reused.

### 6.3 Staleness Rules

| Action | Effect |
|---|---|
| Edit English text | Mark that sentence's Hebrew `hebrew_stale`; mark summaries stale |
| Add English sentence | New row with empty Hebrew variants; summaries stale |
| Delete English sentence | Delete its variants; block if a target is pinned unless the admin confirms unpinning |
| Reorder sentences | Array order changes; Hebrew alignment preserved; summaries stale |
| Edit Hebrew text | Mark Hebrew summary stale; revalidate targets |
| Change target pins | Revalidate both English and Hebrew approval gates |
| Approve English | Lock the English baseline; enable Hebrew translation |
| Translate Hebrew | Generate only missing or stale sentences, with an option to retranslate everything |
| Approve Hebrew | Enable summary generation and publishing |

If English is edited after Hebrew was generated, the affected Hebrew rows get a visible "stale" badge. The admin can translate only the changed sentences.

### 6.4 Status Model

Use separate statuses rather than one overloaded state:

```text
english_status:  draft | generated | reviewed | approved
hebrew_status:   not_started | generated | reviewed | approved | stale
quiz_status:     missing | generated | reviewed | approved | stale (per locale)
summary_status:  missing | generated | approved | stale
publish_status:  draft | published | archived
```

This makes it clear what still needs attention:

- "English approved, Hebrew not started"
- "Hebrew generated, 2 sentences stale"
- "Hebrew approved, summaries stale"
- "Ready to publish"

## 7. Gender Model

Only `male` and `female` variants exist. There is no `neutral` variant.

The variants represent the **pet's grammatical gender**, not the gender of every character in the story. When the user's active pet is female, the runtime selects the `female` variant of each sentence. That sentence may still contain male characters, and their pronouns and agreement stay male.

Example:

```text
Female variant:
She welcomed the old man to her store. He replied quietly.

Male variant:
He welcomed the old man to his store. He replied quietly.
```

Hebrew example:

```text
Female variant:
היא קיבלה את האיש הזקן בברכה אל החנות שלה. הוא ענה בשקט.

Male variant:
הוא קיבל את האיש הזקן בברכה אל החנות שלו. הוא ענה בשקט.
```

Only the pet's verbs, pronouns, and possessive suffixes change. The old man's `הוא ענה` stays masculine.

If a sentence does not refer to the pet, the male and female variants may be identical.

### 7.1 Supporting-Character Map

Episodes may include an optional character map:

```json
{
  "characters": [
    {"name": "{{pet_name}}", "role": "pet"},
    {"name": "the old man", "role": "supporting", "gender": "male"},
    {"name": "the shopkeeper", "role": "supporting", "gender": "female"}
  ]
}
```

The generation and translation prompts must state:

- `{{pet_name}}` is the only character whose grammatical gender changes between variants.
- Supporting characters keep the gender listed in the character map.
- Do not globally replace pronouns.
- Do not change a supporting character's verbs or adjectives.
- If the sentence does not refer to the pet, the two variants should usually be identical.

The admin can edit the character map before approving the English baseline.

### 7.2 Pet Data Changes

- `pets.gender` is only `male` or `female`; `schema_current.sql` defaults it to `male`.
- New pets are assigned `male` or `female` from `pet_types.default_gender`; if that is `random`, choose randomly.
- Existing pets with `neutral` are migrated deterministically, using `pet_types.default_gender` first and then pet ID parity (even IDs become `female`).
- `normalize_pet_gender()` no longer returns `neutral`. For corrupt legacy data, it falls back to `male` and logs a warning.
- The genderless icon and "unknown" label are no longer used by the UI.
- `migrations/008_pet_gender_backfill.sql` backfills existing databases, and `scripts/migrate_pet_gender.py` applies the same rule while printing or writing a change report.

### 7.3 Runtime Changes

In `quest_content.py`:

- `_has_gender_variants()` requires non-empty `male` and `female` variants.
- `resolve_gender_variant()` selects only `male` or `female`. If the requested variant is missing, it falls back to the other variant; validation reports the missing field.
- `apply_personalization()` recognizes dicts with `male`/`female` keys and ignores `neutral`.

In `application.py` and `helpers.py`:

- All gender fallbacks go through `normalize_pet_gender(...)`.
- The neutral/genderless display path has been removed.
- Tests assert male/female behavior instead of neutral fallback.

## 8. Vocabulary Integration

- Targets reference canonical **sense IDs** from the vocabulary database.
- `vocabulary_target_ids` in published JSON is the resolved list of positive sense IDs.
- Runtime quest loading and rendering accept canonical sense IDs only; legacy word/lemma IDs and surface-text target matching are not supported. The offline `questgen migrate-content` importer still reads archived legacy surface targets and maps them to canonical sense IDs.
- A target may be pinned to a sentence key (`sentence_key`) or left free for the episode.
- Missing target vocabulary is created as a draft in the vocabulary lifecycle. Drafts are usable for generation but block publishing until published.
- A target that only has one language form is usable when generating or approving that language; publishing still requires both forms. Missing forms are warnings during authoring and errors at the publish gate.
- The vocabulary editor can create the missing translation and link both senses in one step.
- The admin review queue surfaces generated vocabulary drafts with accept, edit, reject, or merge actions.
- Publish is blocked if any target is still draft or review.

Validation uses approximate matching:

- match against `lemma_form` rows
- strip common prefixes and normalize
- use a small function-word allowlist
- surface unknown words as warnings, not hard failures
- optionally add Stanza later as a deeper validator

`wordfreq` (already a dependency) can flag rare English and Hebrew words as level warnings. It is a heuristic, not a CEFR validator.

## 9. Summaries

- The English summary is generated from the approved English sentences across the line's episodes.
- The Hebrew summary is generated from the approved Hebrew sentences across the line's episodes.
- The Hebrew summary prompt forbids English, Latin letters, parentheses, and glosses.
- Any episode text change or reorder marks the summary `stale`.
- Summaries live on the line JSON because the runtime uses a quest-level summary.
- The admin can edit a summary manually and approve it.
- Publishing is blocked while either summary is stale or missing.

## 10. Quizzes and Progression

### 10.1 Quiz Types

Quizzes are authored and generated per learning locale.

Keep all existing types:

- `cloze` — fill-in-the-blank, linked to a stable sentence key
- `multiple_choice`
- `definition` — asks which word means a target word; the prompt stays in the quiz
  language while the options are short meanings in the other language
  (Hebrew word → English meanings, or English word → Hebrew meanings)
- `reorder` — words or whole sentences
- `count_sequence`
- automatic sentence-building steps generated from the episode's story sentences

Quizzes target 10–12 questions. A draft must pass validation for at least 8
questions, and valid drafts below 10 are extended with deterministic
story-derived cloze and reorder questions. The same story sentence may back
more than one question type, and may back more than one cloze with a different
answer. Definition questions are optional; when the model omits one, it is
built from the episode's target vocabulary when at least two meanings are
available.

A quiz attempt shows up to 10 steps and selects the generated quiz questions
first, so a ten-question quiz presents all ten. If the episode has fewer quiz
questions, the remaining steps are filled with sentence-building tasks.

The admin quiz editor supports:

- generate a draft quiz from the approved story and target vocabulary
- add, edit, delete, and reorder questions
- choose question type
- link cloze questions to stable sentence keys
- edit accepted answers
- edit multiple-choice options and the correct answer
- build reorder questions from words or story sentences
- configure the number of auto-generated sentence-building steps
- validate all questions before approval

### 10.2 Completion and Pass Rule

- A successful quiz completion records the episode in `user_completed_episodes` and awards XP, as it does now.
- The default pass threshold is 85%, configurable per line with an optional per-episode override.
- Failed attempts do not complete the episode and do not start the cooldown.
- Retaking the current quiz is allowed at any time.
- Retaking a passed quiz does not reset or extend the cooldown.
- XP is awarded on the first passing attempt; later retakes earn only the capped practice bonus.

### 10.3 Daily Unlock Gate

Add a gate on top of `has_completed_episode()`:

```text
previous episode completed
AND
next episode available time has passed
```

Suggested table:

```text
user_quest_progress
  user_id, quest_line_id, last_completed_at, next_unlock_at
```

Behavior:

- The first episode of a line is available immediately.
- Completing an episode sets `next_unlock_at` to 24 hours later.
- The next episode remains locked until that time.
- Unlocks do not accumulate. If the user returns after a week, only the next episode is available.
- Each quest line has its own independent cooldown.
- Admins bypass the daily gate for testing.
- The episode page and board show "Next episode unlocks in ..." or "Come back tomorrow."

### 10.4 Quest Board

Group cards by animal and show:

- animal name and image
- series title
- completed episodes / total episodes
- next episode title
- next unlock countdown
- locked/available state

## 11. Generation Architecture

### 11.1 Package Layout

```text
questgen/
  __init__.py
  cli.py                 # click commands
  config.py              # questgen.toml + env overrides
  client.py              # Ollama HTTP client + provider adapter
  schemas.py             # Pydantic models for authoring JSON
  store.py               # atomic JSON read/write, locks, hashes
  prompts/
    english_generate.j2
    hebrew_translate.j2
    summary_generate.j2
    quiz_generate.j2
  tasks/
    english.py
    hebrew.py
    summary.py
    quiz.py
  validate.py
  publish.py
  migrate.py
  eval.py
  worker.py              # SQLite job queue consumer
scripts/
  questgen               # wrapper -> .venv/bin/python -m questgen
  ollama-setup.sh        # install/check/pull models
```

### 11.2 Model Runtime

- Ollama runs in WSL2 at `http://127.0.0.1:11434`.
- Use Ollama's native `/api/chat` with `format` set to a JSON Schema generated from Pydantic.
- Retry once or twice on validation failure, appending the validation error to the prompt.
- Record model name, model digest, prompt version, temperature, and seed with each generation.
- One model loaded at a time is acceptable; set `OLLAMA_MAX_LOADED_MODELS=1`.
- Keep a thin `LLMClient` interface so a hosted OpenAI-compatible endpoint can be added later without changing task code.

Recommended initial models:

| Role | Model |
|---|---|
| Hebrew translation, summaries, and Hebrew quizzes | `aya-expanse:8b` |
| English generation and English quiz JSON | `qwen3:8b` |
| Fast local iteration | `gemma3:4b` |
| Optional quality experiment | `gemma3:12b` (may need partial CPU offload on 8 GB VRAM) |

The eval harness decides the final defaults.

### 11.3 Configuration

```toml
[llm]
provider = "ollama"
# base_url defaults to the local Ollama endpoint; override here or with
# QUESTGEN_LLM_BASE_URL when needed.
timeout_seconds = 180
max_retries = 2

[models]
english = "qwen3:8b"
hebrew = "aya-expanse:8b"
summary = "aya-expanse:8b"
quiz = "qwen3:8b"

[generation]
temperature = 0.2
seed = 42
num_ctx = 8192

[paths]
content = "content"
quests = "quests"
prompts = "questgen/prompts"
runs = ".local/questgen/runs"
locks = ".local/questgen/locks"
db = "distantlife.db"
```

Environment overrides (`QUESTGEN_MODELS_HEBREW=...`) make it easy to test a model without editing the file. The default Ollama base URL is `http://127.0.0.1:11434`; set `[llm].base_url` or `QUESTGEN_LLM_BASE_URL` to override it. `models.quiz` is used for English quizzes; Hebrew quizzes use `models.hebrew` because structured Hebrew output needs the Hebrew-capable model.

### 11.4 Jobs and Concurrency

- One active generation job per episode.
- Editing is locked while a job is running for that episode.
- A global concurrency limit of one is appropriate for a single GPU.
- Every JSON save is atomic: write a temporary file, then rename.
- The UI keeps a content hash/version and rejects stale saves.
- If a job crashes, the episode JSON remains unchanged; the job can be retried.
- Job status, progress, and errors are stored in SQLite.
- Run the Flask app and the worker on the same operating system. The queue is a SQLite file on disk; a worker in WSL and an app on Windows share it through the `/mnt/<drive>` 9p mount, and SQLite cannot coordinate locks or WAL shared memory across the two kernels. The symptom is an intermittent `disk I/O error` when the worker connects or writes. The queue uses the portable rollback journal and a busy timeout so it works on DrvFs, but it still assumes a single OS.
- Generation survives page navigation and app restarts.
- Raw model responses are stored under `.local/questgen/runs/` for debugging and are gitignored.

### 11.5 CLI Commands

```bash
scripts/questgen doctor
scripts/questgen english generate garden-adventure/ep01 --dry-run
scripts/questgen english generate garden-adventure/ep01
scripts/questgen english validate garden-adventure/ep01
scripts/questgen hebrew translate garden-adventure/ep01 --stale-only
scripts/questgen summary generate garden-adventure
scripts/questgen quiz generate garden-adventure/ep01
scripts/questgen publish garden-adventure
scripts/questgen eval --suite golden --models aya-expanse:8b,qwen3:8b,gemma3:12b
scripts/questgen worker
```

`publish` validates every gate and writes the runtime document. `--dry-run` prints the assembled JSON without writing, and `--allow-reorder` performs an explicit republish when published episodes must change order; without it, published lines are append-only.

`doctor` checks Ollama reachability, model presence, GPU visibility, writable directories, database access, and prompt template loading.

`--dry-run` renders and prints the prompt without calling the model, so UI work and tests do not need a GPU.

### 11.6 Evaluation Harness

Create `evals/golden/` with representative episodes and sentences. Score each candidate model on:

- JSON/schema validity rate
- target-word coverage
- Hebrew-only compliance (zero Latin characters)
- sentence-count and alignment accuracy
- gender-agreement spot checks
- summary language correctness
- latency and tokens per second
- retry rate

Output a Markdown report and keep raw responses under `.local/questgen/runs/`.

## 12. Validation and Publish Gates

Block publishing when:

- any episode is not approved in English or Hebrew
- any Hebrew sentence is stale
- any summary is stale or missing
- any target vocabulary is still draft or review
- any target word is missing from the story
- sentence alignment is broken
- any quiz question is invalid
- any quiz references an unknown sentence key
- any locale's quiz has not been approved
- a cloze answer does not appear in its linked sentence
- the line has no episodes

Publishing:

- reads `content/`
- validates the whole line
- assembles the runtime shape
- strips authoring-only fields
- writes `quests/<quest-id>/<quest-id>.json` atomically
- stores a publish snapshot before overwriting
- sets `review.publish = "published"`
- locks episode order

Partial publishing of a line is not allowed.

## 13. Admin UI Surfaces

- **Quest line list** — grouped by animal, showing draft/published state and episode counts.
- **Line editor** — animal, theme, level, unlock cost, titles, summaries, and episode order.
- **Episode editor** — storyline, character map, targets, English review, Hebrew review, and quiz tabs.
- **English review** — editable sentence rows with add/delete/reorder, target pins, regenerate, and approve.
- **Hebrew review** — editable Hebrew rows with stale badges, retranslate changed, and approve.
- **Quiz editor** — generate draft, edit questions, validate, and approve.
- **Vocabulary review queue** — accept, edit, reject, or merge generated vocabulary drafts.
- **Job status** — progress, errors, retry, and cancel.
- **Publish screen** — validation results, runtime JSON preview, and admin-only English/Hebrew playable preview links for the draft.
- **Preview** — admin-only preview of unpublished content, bypassing pet, unlock, and daily cooldown gates. Incomplete drafts fall back to the other locale for missing translations so they can still be reviewed. Preview quiz sessions use a separate session key and never record completion or award XP.

Security requirements:

- admin-only routes
- CSRF protection
- path-safe IDs (no `..`, no slashes)
- atomic temp-file + rename writes
- escaping of generated content in templates
- writable `content/` and `quests/` directories
- prompt-injection awareness, even though only admins author content

## 14. Migration

Because existing quiz content can be removed and user progress need not be preserved:

- Import existing English and Hebrew stories into `content/`.
- Convert each legacy quest into a line with ordered episodes.
- Drop existing quiz questions and generate new quiz drafts from the migrated stories and vocabulary.
- Drop `neutral` from all story sentences. If a legacy sentence has only `neutral`, copy it to both male and female and flag it for review.
- Mark imported content as `review` rather than automatically approved.
- Mark imported lines with mixed-language Hebrew summaries as `summary_status = stale`.
- Resolve existing vocabulary targets to canonical sense IDs; report unresolved targets and create drafts.
- Preserve existing published `quests/` JSON until the migrated content is reviewed and republished.
- Legacy vocabulary tooling and assets are archived under
  `docs/archive/legacy-vocabulary/`; the app no longer reads legacy tables or
  columns.
- Notebook generation assets are archived under `docs/archive/legacy-notebook/`.
  The original per-locale quest files are archived under
  `docs/archive/legacy-quests/`; the runtime only reads canonical
  `quests/<quest-id>/<quest-id>.json` files.
- Hide or disable "Take quiz" links when an episode has no questions.

Run the import with:

```bash
scripts/questgen migrate-content --dry-run
scripts/questgen migrate-content
scripts/questgen migrate-content --force   # rewrite existing lines
```

The command writes `content/quest-lines/<line-id>/` and a JSON report at
`docs/quest-migration-report.json`. It reads the vocabulary database but leaves
the published `quests/` tree untouched. Unresolved targets are inserted as
draft lemmas by default; pass `--no-draft-vocabulary` to only report them. The
report lists every target whose sense is still a draft (blocking publish) plus
the legacy assets that can be archived after the migrated lines are reviewed
and republished.

## 15. Development Environment

Current environment:

- WSL2, 16 CPU threads, 15 GB RAM
- NVIDIA RTX 2080 Super, 8 GB VRAM
- Python 3.12 virtual environment
- No Docker in WSL
- No Ollama installed yet

Bootstrap:

```bash
curl -fsSL https://ollama.com/install.sh | sh
sudo systemctl enable --now ollama
ollama pull aya-expanse:8b
ollama pull qwen3:8b
ollama pull gemma3:4b
```

Environment:

```bash
export OLLAMA_KEEP_ALIVE=30m
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_NUM_PARALLEL=1
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE=q8_0
```

Dependencies to add:

- `pydantic`
- `tenacity`

Do not add `instructor`, `torch`, or `stanza` to the generation path. `requests` is already present and is enough for Ollama's native API.

Machine-specific setup notes live in `.local/questgen-dev-setup.md` and are not committed.

### Deployment Notes

- `content/` and `quests/` must be writable by the process that runs the admin UI, the worker, and `questgen publish`. `quests/` is written only by publish and must never be hand-edited.
- Run the Flask app and the worker on the same operating system with the same filesystem view so they share `distantlife.db` and `.local/questgen/`. Do not run one in WSL and the other on Windows.
- Keep `.local/questgen/runs/` writable so publish snapshots and job artifacts survive; back it up alongside `content/` and `quests/`.
- Only the worker needs network access to the configured Ollama endpoint. The web process reads and writes content and the job queue.

## 16. Risks and Open Questions

### Risks

- **Hebrew model quality.** Mitigated by the eval harness and by keeping the model configurable.
- **A2 is approximate.** Prompt, length, target coverage, and warnings are heuristics; human review remains the final gate.
- **Hebrew morphology.** Without Stanza, target coverage and out-of-vocabulary checks are approximate. Hebrew prefixes and inflections make exact matching noisy.
- **Quiz generation quality.** Generated questions need review; the pass threshold is configurable.
- **Publish safety.** Atomic writes and snapshots reduce risk; git remains the primary content history.
- **Read-only deployment.** `content/` and `quests/` must be writable in the deployment environment.
- **Concurrency.** One GPU and one active job per episode keep the system predictable.
- **Prompt injection.** Only admins author content, but prompts should still treat story text as data.

### Open Questions

- Exact XP amounts for first pass and practice retakes.
- Summary length limits.
- Default quiz question counts per episode.
- Whether the pass threshold override is per line or per episode.
- Whether to add Stanza in a later phase for deeper validation.
- Whether to expose a publish rollback UI in the first version.
- Final model defaults after the eval harness runs.

## 17. Decision Log

| Date | Topic | Decision |
|---|---|---|
| 2026-12-07 | Authoring surface | Admin web UI |
| 2026-12-07 | Content source | JSON files in `content/`; runtime in `quests/` |
| 2026-12-07 | Hierarchy | One animal per quest line; ordered episodes |
| 2026-12-07 | Vocabulary | Canonical sense IDs; missing words become drafts |
| 2026-12-07 | Gender | Remove `neutral`; male/female variants represent the pet |
| 2026-12-07 | English flow | Generate, review/edit, approve |
| 2026-12-07 | Hebrew flow | Translate approved English 1:1, review, approve |
| 2026-12-07 | Summaries | English from English; Hebrew from Hebrew |
| 2026-12-07 | Quizzes | Keep all types; generate drafts; admin edits |
| 2026-12-07 | Progression | Pass threshold 85%; 24-hour per-line cooldown |
| 2026-12-07 | Generation runtime | Ollama in WSL2; local default, optional hosted adapter |
| 2026-12-07 | Generation code | Standalone `questgen` CLI + worker |
| 2026-12-07 | Flask | Keep Flask as app and admin UI |
