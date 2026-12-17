# RepoFlux Web API Reference (`v1.3.0`)

All JSON endpoints live under `/api/v1/` and are served by FastAPI + Uvicorn (pure Python).

## Authentication & CSRF

- Every `/api/v1/*` endpoint **except** `GET /api/v1/auth/me` (returns `{authenticated: false, needs_setup: ...}` when signed out), `POST /api/v1/auth/setup`, `POST /api/v1/auth/login`, and `GET /api/v1/status/health` (minimal payload) requires a valid `rf_session` `HttpOnly` cookie.
- Every state-changing request (`POST`, `PUT`, `PATCH`, `DELETE`) on authenticated routes requires a matching `X-CSRF-Token` header obtained from `/api/v1/auth/login` or `GET /api/v1/auth/me`.
- All `/api/` responses include `Cache-Control: no-store, max-age=0`.
- Interactive OpenAPI docs are **disabled by default** (`web.expose_docs: false`). When explicitly enabled, offline API docs are served at `/api/docs` and the raw schema at `/api/openapi.json` — both behind session authentication, with zero external CDN dependencies.

## Endpoint Overview

| Group | Base Path | Key Routes |
| --- | --- | --- |
| Auth | `/api/v1/auth` | `GET /me`, `POST /setup`, `POST /login`, `POST /logout`, `POST /password` |
| Status | `/api/v1/status` | `GET /health` (minimal unauth), `GET /overview`, `GET /about` |
| Discovery | `/api/v1/discovery` | `GET /state`, `POST /scan`, `POST /pause`, `POST /resume`, `PUT /config`, `GET /categories`, `PATCH /categories/{id}`, `GET /rejections` |
| Repositories | `/api/v1/repositories` | `GET ""`, `GET /trending`, `GET /hidden-gems`, `GET /{github_id}`, `POST /{github_id}/block`, `POST /{github_id}/recapture`, `POST /{github_id}/deliver` |
| Screenshots & Capture | `/api/v1/screenshots` | `GET /gallery`, `GET /folder/{folder_name}`, `GET /image`, `GET /capture/state`, `POST /capture`, `PUT /capture/settings` |
| Packages | `/api/v1/packages` | `GET ""`, `GET /folders`, `GET /folders/{folder_name}`, `GET /file`, `GET /download/{filename}`, `POST /verify/{filename}`, `POST /rebuild/{folder_name}` |
| Telegram | `/api/v1/telegram` | `GET /status`, `PUT /config`, `POST /test`, `POST /pause`, `POST /resume`, `POST /retry-failed`, `GET /history` |
| Queue | `/api/v1/queue` | `GET ""`, `POST /pause`, `POST /resume`, `POST /retry`, `POST /tasks/{id}/cancel`, `PATCH /tasks/{id}/priority`, `POST /uncertain/{github_id}/resolve` |
| Analytics | `/api/v1/analytics` | `GET /summary`, `GET /export?fmt=csv\|json` |
| Watchlists | `/api/v1/watchlists` | `GET ""`, `POST ""`, `DELETE /{id}` |
| Favorites | `/api/v1/favorites` | `GET ""`, `POST ""`, `DELETE /{github_id}` |
| Scheduler | `/api/v1/scheduler` | `GET ""`, `PUT ""` |
| System | `/api/v1/system` | `GET /metrics`, `GET /health`, `GET /audit` |
| Logs | `/api/v1/logs` | `GET ""`, `GET /stream` (SSE), `GET /download` |
| Settings | `/api/v1/settings` | `GET ""`, `PUT ""` |
| Backups | `/api/v1/backups` | `GET ""`, `POST ""`, `POST /verify/{filename}`, `GET /download/{filename}`, `POST /restore` |
| Updates | `/api/v1/updates` | `GET /status`, `POST /check`, `POST /apply`, `POST /rollback` |
| Events | `/api/v1/events` | `GET /stream` (authenticated SSE, `FluxEvents`), `GET /recent` |
| Docs | `/api/v1/docs` | `GET ""`, `GET /{doc_id}` (allowlisted Markdown files only) |

## Behavioral Notes

- **Duplicate & uncertain deliveries:** `POST /api/v1/repositories/{github_id}/deliver` returns `409 Conflict` for already-delivered or `uncertain` repositories unless `{"confirm_resend": true}` is explicitly sent.
- **Manual capture:** `POST /api/v1/screenshots/capture` defaults to `send_to_telegram: false` (local-only) and accepts only validated public `https://github.com/<owner>/<repo>` URLs.
- **Backups:** `GET /api/v1/backups/download/{filename}` rejects plaintext credential backups with `403 Forbidden`, and requires `?allow_encrypted_secrets=true` for encrypted credential backups. `POST /api/v1/backups/restore` requires `{"confirm": true}`. `.db` pre-migration snapshots are listed without download URLs.
- **Updates:** `POST /api/v1/updates/apply` requires `{"confirm": true}` and returns `409 Conflict` if a scan or capture is currently running.
- **Analytics export:** `GET /api/v1/analytics/export` paginates stored rows up to 5,000 repositories per export and supports `days`, `since`, and `until` query parameters.
- **Rate limiting:** Per-IP sliding-window limiter defaults to 240 API requests per 60 seconds (`429 Too Many Requests` with `Retry-After: 60`). Static assets are excluded.
