# Phase 2: Reproducible database, tests, and CI groundwork

Status: implemented (December 2026)

## Goal

Make a fresh clone able to run the full test suite without a developer database
or a running Redis instance, and document the path to CI.

## Decisions

- **Production database replacement:** the production database will be replaced
  wholesale on the next deploy, so this phase does not replay the historical
  migrations. `migrations/` remains as history; `schema_current.sql` is the
  canonical structure.
- **Structure-only schema:** `schema_current.sql` is generated from the current
  development database with `db_init.py dump-schema`. It contains no rows and
  excludes the archived `*_old_archived_*` cutover tables.
- **Seed data, not a binary database:** `tests/fixtures/min_seed.sql` contains
  languages, parts of speech, pet types, one vocabulary set, and the quest
  vocabulary used by tests. It contains no users, pets, owners, or progress
  data.
- **Redis is production-only for tests:** Redis still backs sessions and rate
  limiting in production. Tests use the filesystem session backend and an
  in-memory limiter. No Redis server is required.

## What changed

| File | Purpose |
| --- | --- |
| `schema_current.sql` | Canonical, structure-only SQLite schema |
| `scripts/db_init.py` | `init`, `validate`, `backup`, and `dump-schema` commands |
| `tests/fixtures/min_seed.sql` | Deterministic vocabulary/reference fixture (no user data) |
| `tests/support.py` | Creates an isolated test database before `application` is imported |
| `tests/__init__.py` | Makes the tests directory a package |
| `scripts/test.sh` | Full and `--fast` test runs against a disposable DB |
| `scripts/bootstrap.sh` | Linux/WSL/Windows-Git-Bash setup |
| `application.py` | `SESSION_TYPE`, `RATELIMIT_STORAGE_URI`, `RATELIMIT_ENABLED` env knobs |
| `quest_content.py` | Vocabulary logging is opt-in; no import-time log file |
| `helpers.py`, `fileparser.py` | Removed unused Redis client imports |
| `tests/test_*.py` | Integration tests import `tests.support` first |
| `.gitignore` | Ignores `.ruff_cache/`, SQLite sidecar files, and `static/files/*` |

## Commands

```sh
# One-time setup (creates .venv, installs dependencies, creates .local/dev.db)
bash scripts/bootstrap.sh

# Full suite (isolated database, no Redis)
bash scripts/test.sh

# Fast subset (no Flask app or Redis)
bash scripts/test.sh --fast

# Build a database explicitly
python scripts/db_init.py init --db /tmp/dl_test.db --seed tests/fixtures/min_seed.sql
python scripts/db_init.py validate --db /tmp/dl_test.db --require-seed

# Safely copy a database before destructive work
python scripts/db_init.py backup --db distantlife.db --out .local/backups/

# Regenerate the schema snapshot after a deliberate schema change
python scripts/db_init.py dump-schema --db distantlife.db --out schema_current.sql
```

## How test isolation works

`tests/support.py` runs before `application` is imported and:

1. Uses `SQLITE_DB_PATH` when set (as `scripts/test.sh` does), otherwise creates
   a temporary directory.
2. Refuses to run against the repository's `distantlife.db`.
3. Creates the database from `schema_current.sql` plus the seed when missing.
4. Sets `FLASK_ENV=testing`, `SECRET_KEY`, `SESSION_TYPE=filesystem`,
   `RATELIMIT_STORAGE_URI=memory://`, `RATELIMIT_ENABLED=0`, and disables the
   vocabulary log.
5. Deletes the temporary directory at process exit.

The dev database guard is also enforced when a test module is run directly.

## Environment variables

| Variable | Default | Notes |
| --- | --- | --- |
| `SQLITE_DB_PATH` | `distantlife.db` | Tests override this with a disposable path |
| `SECRET_KEY` | dev-only fallback | Set explicitly outside development |
| `SESSION_TYPE` | `redis` | `filesystem` enables Redis-free local/test runs |
| `RATELIMIT_STORAGE_URI` | `REDIS_URL` | `memory://` for tests/local Redis-free runs |
| `RATELIMIT_ENABLED` | `1` | `0` disables the limiter |
| `RATELIMIT_DEFAULT_LIMITS` | `120 per minute,2000 per hour` | Comma-separated global defaults for routes without explicit limits |
| `DISTANTLIFE_VOCAB_LOG` | off | Set to a path to enable vocabulary-resolution logging |
| `FLASK_ENV` | `development` | `testing` is used by the suite |

Production defaults are unchanged: Redis sessions and Redis-backed limits.

## Verification

```text
bash scripts/test.sh        -> 56 tests, OK
bash scripts/test.sh --fast -> 28 tests, OK (~0.4s)
```

The development `distantlife.db` and `vocab_resolution.log` were not modified
during verification.

## Follow-ups (Phase 3 and 4)

- Phase 3 is implemented; see `docs/phase3-ci.md` for pinned dependencies, the
  Ruff baseline, and `.github/workflows/ci.yml`.
- Phase 4 remaining work: application hardening (security headers, upload
  limits, reverse-proxy handling, cookie policy). The production secret check
  is already in place.
- Normalize line endings (`.gitattributes`/`.editorconfig`) before enabling
  formatters.

## Notes and caveats

- The legacy pre-lemma `schema.sql` is archived at
  `docs/archive/legacy-vocabulary/schema.sql` for reference only. New
  databases must use `schema_current.sql`.
- The seed was derived from the development vocabulary. Regenerate or extend it
  when tests need new fixture words, but never copy production user data into it.
- The full suite takes ~48 seconds, mostly password hashing in integration
  tests; use `--fast` while iterating on validation/quest parsing.
- Line endings are normalized to LF in the repository and working tree by
  `.gitattributes`; `.editorconfig` keeps new edits consistent. Run
  `git add --renormalize .` if a Windows editor reintroduces CRLF.
