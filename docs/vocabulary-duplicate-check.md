# Vocabulary duplicate check

Status: implemented (December 2026)

The admin create form now checks for existing vocabulary before adding a new
lemma, so the same primary form is not created twice by accident.

## Live suggestions

While the admin types a primary form and chooses a language, the form calls:

```text
GET /admin/vocabulary/search/?q=<text>&language_id=<id>
```

Results are rendered below the primary-form field with links to the existing
edit pages, their gloss, and their state. The lookup is language-specific and
uses the normal normalized search key, so English case differences and Hebrew
nikkud differences do not hide a match.

## Exact-duplicate guard

On `POST /admin/vocabulary/create/`, the server looks for a lemma in the same
language whose primary form has the same normalized search key.

- If a match exists, the form is re-rendered with the matches and a
  **Create anyway** checkbox. No lemma is inserted.
- If **Create anyway** is checked (`allow_duplicate=1`), the lemma is created.
  This is intended for genuine homonyms or different senses.
- Matches in another language do not block creation.
- Archived lemmas still count as duplicates.

When a Hebrew primary form is pasted with nikkud, the vowel marks are moved
into the vocalization field and the primary form is saved without them. If the
vocalization field already has a value, that value is kept. The same rule
applies to the edit form.

## Implementation

- `lexicon.find_duplicate_lemmas()` performs the exact, language-specific check.
- `static/admin-vocabulary-duplicates.js` drives the live suggestions.
- `templates/admin/vocabulary_create.html` renders the panel and the override.
- `tests/test_admin_routes.py` covers blocking, overriding, cross-language
  forms, nikkud moving into vocalization, and the rendered panel.

## Verification

```text
ruff check .                  -> All checks passed
bash scripts/test.sh          -> 104 tests, OK
bash scripts/test.sh --fast   -> 47 tests, OK
npm run build:css             -> stable (no diff on a second build)
```
