# Phase 3: CI and dependency tooling

Status: implemented (December 2026)

## Goal

Turn the hermetic test suite from Phase 2 into a repeatable CI check, with
pinned dependencies and a lint baseline.

## Decisions

- **Python 3.12 in CI.** The suite is verified on 3.12 (the version used by the
  development `.venv` and CI). The application code has no 3.13/3.14-only
  requirements.
- **Pinned direct dependencies plus a resolved lock.** `requirements.txt`
  contains the eight runtime packages with exact versions.
  `requirements.lock` is generated with `uv pip compile` and pins every
  transitive dependency. CI and contributors install the lock.
- **Unittest stays the runner.** The suite already uses `unittest`; adding
  pytest would duplicate the runner without adding coverage.
- **Narrow Ruff baseline.** Only defect-focused rules (`E4`, `E7`, `E9`, `F`)
  are enabled for now. Broader style rules would produce a large diff on top of
  the existing line-ending churn.

## What changed

| File | Purpose |
| --- | --- |
| `requirements.txt` | Exact versions of the eight runtime dependencies |
| `requirements.lock` | Fully resolved dependency set for Python 3.12 |
| `requirements-dev.txt` | Lock plus `ruff` and `pip-audit` |
| `pyproject.toml` | Ruff target version, exclusions, rule selection |
| `.github/workflows/ci.yml` | Tests, lint, and CSS drift checks |
| `scripts/bootstrap.sh` | Installs the dev requirements and uses `npm ci` |
| `application.py`, `scripts/vocab_importer.py`, `tests/test_vocab_importer.py` | Fixed the ten pre-existing Ruff findings |
| `README.md` | Documents lint and CI commands |

## CI jobs

1. **Tests (Python 3.12)** — installs `requirements-dev.txt`, runs
   `ruff check .`, then `bash scripts/test.sh`. No Redis service is needed
   because the suite selects filesystem sessions and an in-memory limiter.
2. **CSS build** — runs `npm ci`, `npm run build:css`, and
   `git diff --exit-code -- static/styles.css`, so Sass sources and the
   committed stylesheet cannot drift.

Both jobs run on pushes to `main`/`master` and on pull requests.

## Commands

```sh
# Install the same tooling as CI
python -m pip install -r requirements-dev.txt

# Lint
ruff check .

# Full suite / fast suite
bash scripts/test.sh
bash scripts/test.sh --fast

# Regenerate the lock after a deliberate dependency change
uv pip compile requirements.txt --python-version 3.12 -o requirements.lock

# Advisory vulnerability scan (not part of CI)
pip-audit -r requirements.lock
```

## Verification

```text
ruff check .                -> All checks passed
bash scripts/test.sh        -> 56 tests, OK
bash scripts/test.sh --fast -> 28 tests, OK
npm run build:css           -> no diff in static/styles.css
```

## Notes and caveats

- `npm ci` reports two high-severity advisories in the Sass build toolchain.
  They are dev-only (CSS compilation) and do not ship to users; revisit when
  Sass publishes a fix.
- The worktree is normalized to LF via `.gitattributes` and `.editorconfig`.
  If a Windows editor reintroduces CRLF, run `git add --renormalize .` to
  restage the LF versions.
- `pip-audit` is intentionally advisory for now. Wiring it into CI would make
  the build fail on unrelated transitive advisories; schedule it as a periodic
  job once the dependency update workflow exists.
- Hashes are intentionally omitted from `requirements.lock`. Pip's
  hash-checking mode applies to a whole install, so hashing the runtime lock
  would reject the unhashed dev tools and the Linux-only uWSGI server layered on
  top. Exact versions still pin the resolution; add a dedicated hashed lock per
  environment if supply-chain verification is required.
- A Content-Security-Policy is deferred to Phase 4 because the templates use
  Google Fonts, Font Awesome, and inline handlers.
