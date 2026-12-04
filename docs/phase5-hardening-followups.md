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

The Ruff formatter (Black-style line wrapping) is enabled. The one-time
formatting pass touched 21 Python files plus Python snippets in two docs; CI now
runs `ruff format --check .` alongside `ruff check .`.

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

Routes without an explicit limit use a global default of **120 requests per
minute** and **2,000 per hour**, keyed the same way. Static assets are exempt so
a single page load does not consume the budget, and routes with explicit limits
override the defaults. Override the defaults with
`RATELIMIT_DEFAULT_LIMITS` (comma-separated Flask-Limiter limits; empty disables
the global default). Behind a reverse proxy, set `TRUST_PROXY=1` so the client
address used for anonymous keys is not the proxy's address.

## 3. Content-Security-Policy (enforced)

Every response now carries an enforced `Content-Security-Policy`:

```text
default-src 'self'; script-src 'self' https://kit.fontawesome.com;
style-src 'self' 'unsafe-inline' https://fonts.googleapis.com
https://ka-p.fontawesome.com https://ka-f.fontawesome.com;
font-src 'self' data: https://fonts.gstatic.com
https://ka-p.fontawesome.com https://ka-f.fontawesome.com;
img-src 'self' data: https:;
connect-src 'self' https://kit.fontawesome.com https://ka-p.fontawesome.com
https://ka-f.fontawesome.com; frame-ancestors 'self';
base-uri 'self'; form-action 'self'; object-src 'none'
```

To make `script-src` strict:

1. Inline `confirm()` handlers were replaced with `data-confirm` attributes
   handled by `static/main.js`.
2. The two inline quiz scripts moved to `static/quiz-episode.js`.
3. Dynamic progress widths use the existing `progress-width-N` utility classes
   instead of inline `style` attributes.
4. Google Fonts and the Font Awesome kit are still loaded from their CDNs, so
   their hosts remain in `style-src`, `font-src`, and `connect-src`.

`style-src` keeps `'unsafe-inline'` because the Font Awesome kit injects a
`<style>` element at runtime. The kit stays on Font Awesome's CDN; we are not
self-hosting the icon CSS or webfonts, so this is an accepted constraint.

## 4. Scheduled dependency audit

`.github/workflows/audit.yml` runs `pip-audit -r requirements.lock` every Monday
and on demand. It uses the pinned `pip-audit` version from
`requirements-dev.txt`.

The workflow is **advisory**: it is not a required check, does not block pull
requests or releases, and does not open issues automatically. The maintainer
reviews the weekly run and updates the lock when a finding is actionable;
accepted exceptions are noted in the commit or pull request that updates the
lock.

## Verification

```text
ruff check .                  -> All checks passed (E4,E7,E9,F,I,B)
ruff format --check .         -> 45 files already formatted
bash scripts/test.sh          -> 111 tests, OK
bash scripts/test.sh --fast   -> 47 tests, OK
```

The rate-limit behavior tests start fresh processes with the limiter enabled:
one makes nine login attempts and verifies that the ninth returns 429; another
exceeds the global default on `/about` and verifies the 429; a third overrides
`RATELIMIT_DEFAULT_LIMITS` and verifies the smaller limit takes effect.
