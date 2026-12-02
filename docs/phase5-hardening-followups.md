# Phase 5: Hardening follow-ups

Status: implemented (December 2026)

This phase completes the low-risk items left open by the Phase 3/4 hardening
work.

## 1. Broader lint rules

`pyproject.toml` now enables import sorting (`I`) and bugbear (`B`) in addition
to the defect rules. The 13 pre-existing unsorted import blocks were fixed with
`ruff check --fix`.

Because import sorting can move `import tests.support` below `application` or
`connections`, `tests/__init__.py` now imports the bootstrap itself. Importing
any `tests.*` module therefore sets `SQLITE_DB_PATH` and the test-only session,
rate-limit, and logging settings before `application`/`connections` are
imported. This removes an ordering dependency that would otherwise only fail
when a module was run directly.

The Ruff formatter (Black-style line wrapping) is still deferred: it would
rewrite 19 files in a purely cosmetic diff. Enable it separately when a quiet
formatting commit is acceptable.

## 2. Per-endpoint rate limits

Write-heavy routes now carry explicit limits in addition to the existing
login/signup/password limits:

| Route | Limit |
| --- | --- |
| `POST /quiz/<quest>/<episode>/submit` | 60 per minute |
| `POST /quiz/set/` | 60 per minute |
| `POST /create/set/` | 20 per minute |
| `POST /admin/upload/` | 10 per minute |
| `POST /uploadwordset` | 10 per minute |
| `POST /adopt` | 20 per minute |
| `POST /activate/` | 30 per minute |

`user_or_ip_limit_key` keys signed-in traffic by user ID and anonymous traffic
by client address. Limits are still disabled in the test environment by
default. `tests/test_rate_limits.py` checks route coverage in-process and runs
the behavioral throttle check in a fresh subprocess with
`RATELIMIT_ENABLED=1`, because Flask-Limiter cannot be re-initialized after the
app has served a request.

## 3. Content-Security-Policy (report only)

Every response now carries `Content-Security-Policy-Report-Only`:

```text
default-src 'self'; script-src 'self' 'unsafe-inline' https://kit.fontawesome.com;
style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://ka-f.fontawesome.com;
font-src 'self' data: https://fonts.gstatic.com https://ka-f.fontawesome.com;
img-src 'self' data: https:;
connect-src 'self' https://ka-f.fontawesome.com; frame-ancestors 'self';
base-uri 'self'; form-action 'self'; object-src 'none'
```

Report-only mode adds visibility without breaking the current UI, which still
uses inline `confirm()` handlers, two inline quiz scripts, Google Fonts, and the
Font Awesome kit. To enforce the policy later:

1. Move the inline handlers and quiz scripts into `static/`.
2. Self-host fonts and Font Awesome (or keep those hosts and drop
   `'unsafe-inline'`).
3. Switch the header from `Content-Security-Policy-Report-Only` to
   `Content-Security-Policy`.

## 4. Scheduled dependency audit

`.github/workflows/audit.yml` runs `pip-audit -r requirements.lock` every Monday
and on demand. It uses the pinned `pip-audit` version from
`requirements-dev.txt`. A failure is a prompt to update the lock rather than a
blocker on every pull request.

## Verification

```text
ruff check .                  -> All checks passed (E4,E7,E9,F,I,B)
bash scripts/test.sh          -> 64 tests, OK
bash scripts/test.sh --fast   -> 28 tests, OK
```

The rate-limit behavior test starts a fresh process with the limiter enabled,
makes nine login attempts, and verifies that the ninth returns 429.

## Remaining

- Enforce the CSP after the template changes above.
- Run `ruff format .` in a dedicated commit and add `ruff format --check` to CI.
- Consider a global default limit once reverse-proxy deployment and
  `TRUST_PROXY` usage are documented for every environment.
- Decide how scheduled audit failures are triaged and who owns dependency
  updates.
