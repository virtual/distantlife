# Phase 4: Application security hardening

Status: implemented (December 2026)

## Goal

Close the low-effort security gaps that do not require a redesign: response
headers, cookie policy, upload limits, and reverse-proxy trust.

## What changed

| Area | Change |
| --- | --- |
| Security headers | `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, and `Permissions-Policy` on every response |
| Transport | `Strict-Transport-Security` when secure cookies are enabled |
| Cookies | `SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SAMESITE=Lax`, `SESSION_COOKIE_SECURE` on in production |
| Uploads | `MAX_CONTENT_LENGTH` defaults to 2 MiB; oversized requests return 413 |
| Proxy | `ProxyFix` is applied only when `TRUST_PROXY` is enabled |
| Secrets | Production still refuses to start without `SECRET_KEY` (existing behavior) |

`application.py` is the only application file that changed. A new test module,
`tests/test_security_headers.py`, covers the headers, cookie flags, and the
upload limit.

## Environment variables

| Variable | Default | Notes |
| --- | --- | --- |
| `SECRET_KEY` | dev fallback | Required when `FLASK_ENV=production` |
| `FLASK_ENV` | `development` | `production` enables secure cookies and disables the dev secret fallback |
| `SESSION_COOKIE_SECURE` | on in production | Set `0` only for a production deployment served over plain HTTP |
| `SESSION_COOKIE_SAMESITE` | `Lax` | `Strict` is safe for this app if cross-site navigation is not needed |
| `MAX_UPLOAD_BYTES` | `2097152` (2 MiB) | Applies to all request bodies, including CSV uploads |
| `TRUST_PROXY` | off | Enable only behind a trusted reverse proxy |
| `RATELIMIT_DEFAULT_LIMITS` | `120 per minute,2000 per hour` | Comma-separated Flask-Limiter limits for routes without explicit limits; empty disables the global default |

`ProxyFix` trusts one hop of `X-Forwarded-For`, `X-Forwarded-Proto`,
`X-Forwarded-Host`, and `X-Forwarded-Port`. Enabling it without a proxy lets
clients spoof their address (and therefore the rate-limit key) and the request
scheme.

## Deployment checklist

1. Set `FLASK_ENV=production` and a strong `SECRET_KEY`.
2. Serve over HTTPS, either directly or through a reverse proxy with
   `TRUST_PROXY=1`.
3. Keep `SESSION_TYPE=redis` and a reachable `REDIS_URL` for server-side
   sessions and rate limiting.
4. Confirm `/login` responses include the headers above; `curl -I` is enough.
5. Keep the default 2 MiB upload limit unless the CSV importer needs more.

## Verification

```text
python -m unittest tests.test_security_headers -v -> 4 tests, OK
bash scripts/test.sh                              -> 60 tests, OK
ruff check .                                      -> All checks passed
```

## Follow-ups

Phase 5 (`docs/phase5-hardening-followups.md`) added per-endpoint and global
default rate limits, an enforced CSP, import sorting, Ruff formatting, and a
scheduled pip-audit workflow.

The scheduled audit workflow is advisory: it does not block pull requests or
releases, and the maintainer reviews the weekly run.
