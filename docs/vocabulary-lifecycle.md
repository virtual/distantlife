# Vocabulary lifecycle

Vocabulary lemmas move through five states, enforced by the `lemma.state`
check constraint:

| State | Learner visible | Meaning |
| --- | --- | --- |
| `draft` | no | Imported or newly typed, not reviewed |
| `review` | no | Awaiting editorial review |
| `approved` | no | Reviewed but not released |
| `published` | yes | Available in sets, quizzes, and quests |
| `archived` | no | Retired; `archived_at` is set |

## Draft → published

`scripts/vocab_importer.py` creates `draft` lemmas. To publish them:

1. Open **Admin → Vocabulary** and filter by status `draft`.
2. Select rows and use **Publish**, or open a single lemma and set its status.
3. Editing a lemma to `published` clears `archived_at`; setting it to
   `archived` stamps `archived_at` once.

Bulk actions accept only `publish` and `archive`. Single-lemma edits accept any
state in the list above and reject unknown values.

## Learner reads

These helpers filter to published content by default:

- `helpers.get_sets()`
- `helpers.get_set_by_id()`
- `helpers.get_words_by_set_id()`
- `helpers.get_word_translation()`
- `lexicon.get_sense_translations(..., published_only=True)`

A set is hidden when its name lemma is unpublished or when it has no published
items. Learner word counts include only published items.

Admin screens pass `published_only=False` (and
`include_unpublished=True` for translations) so drafts remain editable. Quest
vocabulary remains content-authored: a quest resolves the exact sense IDs it
references, independent of the set browser.

## Translation links

The admin vocabulary edit page shows every sense of the lemma with its linked
senses, including the language, target state, and an edit link. The runtime
reads canonical links attached to the source sense; it does not infer links
from legacy one-sided rows.

New links are chosen with a type-ahead search over the opposite language
(`GET /admin/vocabulary/search/?q=...&language_id=...`). The visible text input
also works without JavaScript as an exact primary-form fallback. Linking writes
both directions; unlinking removes both directions.
