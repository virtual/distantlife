# POS and schema hardening

Status: implemented (December 2026)

This change makes part-of-speech (POS) data consistent across imports, the
admin UI, and the two columns that store it (`lemma.pos_id` and
`sense.part_of_speech`).

## Canonical labels

`pos.py` defines one short canonical label per part of speech:

| Canonical | Accepted aliases |
| --- | --- |
| `noun` | `noun`, `n` |
| `verb` | `verb`, `v` |
| `adj` | `adjective`, `adj` |
| `adv` | `adverb`, `adv` |
| `prep` | `preposition`, `prep` |
| `pron` | `pronoun`, `pron` |
| `conj` | `conjunction`, `conj` |
| `det` | `determiner`, `det` |
| `interj` | `interjection`, `interj` |
| `num` | `numeral`, `num` |
| `part` | `particle`, `part` |
| `phrase` | `phrase` |
| `other` | `other` |

Unknown labels are kept in lower case rather than discarded. The CSV upload
path and `scripts/vocab_importer.py` both resolve labels through
`resolve_pos_id()`, so `adjective` and `adj` reuse the same `word_type` row.

## Schema

- `word_type.type` is `NOT NULL` and case-insensitively `UNIQUE`.
- `lemma.pos_id` and `sense.part_of_speech` are foreign keys to
  `word_type(id)`.
- SQLite connections enable `PRAGMA foreign_keys = ON`.

`scripts/db_init.py validate` now checks that:

- no `word_type` labels are empty or duplicated case-insensitively;
- every non-null `lemma.pos_id` and `sense.part_of_speech` points at a real
  `word_type` row;
- each lemma's `pos_id` matches its primary sense's `part_of_speech`.

The developer `distantlife.db` still has the old duplicate rows
(`adjective` and `adj`). It is intentionally left untouched because the
production database will be rebuilt from the canonical schema; running
`db_init.py validate` against that old file will report the duplicates.

## Admin UI

- Creating or editing a lemma rejects an unknown POS ID with a form error
  instead of raising an exception.
- Editing a lemma updates both `lemma.pos_id` and the primary sense's
  `part_of_speech` in the same request, so the two cannot drift.
- An invalid `pos_id` query parameter on the vocabulary list is ignored
  instead of returning a 500.

## Verification

```text
ruff check .                  -> All checks passed
bash scripts/test.sh          -> 99 tests, OK
bash scripts/test.sh --fast   -> 47 tests, OK
```
