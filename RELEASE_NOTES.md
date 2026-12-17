# RepoFlux v1.3.0 — Professional Web Dashboard & Centralized Control

**Release date:** 2026-12-16  
**Developer:** Dinesh Pathro ([GitHub](https://github.com/mrdineshpathro) · [Instagram](https://www.instagram.com/mr_dineshpatro) · [Buy Me a Coffee](https://buymeacoffee.com/mrdineshpathro))  
**Repository:** https://github.com/mrdineshpathro/RepoFlux  
**Tagline:** *Discover. Capture. Deliver. Repeat.*

> RepoFlux v1.3.0 is an incremental upgrade from v1.2.0. All existing discovery, ViralScore ranking, hidden gems, quality filtering, watchlists, favorites, FluxCapture V3, FluxSlice, FluxQuality, FluxPack, Telegram Smart Folder Delivery V3, adaptive scheduling, duplicate prevention, FluxGuard, and secure update workflows are preserved.

---

## Highlights

### 1. Optional Lightweight Web Server & Versioned API (`repoflux/web/`)
- Install with `pip install 'repoflux[web]'` (FastAPI, pure-Python Uvicorn, Pydantic, Jinja2). Core CLI dependencies stay minimal (`requests`, `PyYAML`, `rich`, `tzdata`). No Node.js at runtime, no Docker, and no root required.
- Shares the **exact same** SQLite database, `config.yaml`, `.env`, and backend services as the CLI — never runs a second automation worker or duplicate scheduler.
- 18 REST API routers under `/api/v1/` plus allowlisted offline Markdown `/api/v1/docs`.
- **FluxEvents** (`/api/v1/events/stream`, 25 event types) and **Live Logs** (`/api/v1/logs/stream`): authenticated, bounded SSE streams with `_SSEAwareGZipMiddleware` bypassing `*/stream`.
- **FluxMonitor** (`repoflux/monitoring/`): 2-second TTL-cached CPU, RAM/RSS, disk, optional `Termux:API` battery/Wi-Fi, SQLite integrity/size, and browser readiness telemetry. Missing platform telemetry is reported as unavailable rather than fabricated.

### 2. Zero-CDN Offline Frontend & Optional PWA
- Locally bundled HTML5/CSS3/JS and zero-dependency SVG charts (dark cyber theme default with light toggle; desktop sidebar + mobile bottom navigation bar).
- 21 routes covering all 20 navigation sections plus Capture Manager: Overview, Discover (with custom `discovery.keywords`), Repositories (table/card, filters/sort/pagination, explicit resend confirmation), Trending (predicted `ViralScore` vs. measured growth), Hidden Gems, Watchlists, Favorites, Screenshots (lazy JPEG previews preserving originals, scrollable full-page, lightbox with zoom/swipe/keyboard), Capture Manager (local-only default), Packages (ZIP browse/verify/rebuild & SHA-256), Telegram (`@PostRepo_bot`, masked creds), Delivery Queue (manual `delivery_uncertain` reconciliation), Analytics (15 real-data charts, 5 date ranges including Custom, CSV/JSON export up to 5,000 rows), Scheduler, System Monitor, Live Logs, Settings, Backups, Updates, Documentation, and About.
- Optional PWA (`manifest.json`, icons, `service-worker.js`) caches only public UI assets and `/offline`, never caches `/api/` or `/login`, and clears caches on logout.

### 3. Security by Default
- Default bind: **`http://127.0.0.1:8080`**. Non-loopback binding requires explicit `web.allow_remote_access: true`, `authentication_required: true`, and an admin password.
- Mandatory first-time admin setup (no default password), salted `scrypt` password hashing, SHA-256-hashed 32-byte `HttpOnly`/`SameSite=Lax` sessions, progressive lockout (5 failures) + IP cap (20/15m), CSRF tokens, Host & strict Origin validation, 2 MiB body cap, per-IP rate limiting (240/min default), strict CSP (`script-src 'self'`), secret redaction, anti-traversal containment, and `web_audit_log`.
- OpenAPI docs are disabled by default (`web.expose_docs: false`); when enabled, served offline behind authentication at `/api/docs` and `/api/openapi.json`.

### 4. CLI, Installer & Migrations
- `repoflux web {start,stop,restart,status,open,logs,password-reset,enable,disable,doctor}` (`--host`, `--port`, `--foreground`, `--lines`, `--username`, `--password-stdin`).
- Automatic v3 → v4 SQLite migration (`web_users`, `web_sessions`, `web_audit_log`, `web_login_attempts`, 9 indexes) with pre-migration backup, and config v3 → v4 (`web`, `monitoring`, `analytics`, `scheduler`, `discovery.keywords`, 9 env overrides).
- Updated `scripts/install.sh` (`--with-web` / `--skip-web`) with honest Termux `pydantic-core` installation guidance (`pkg install rust` or TUR PyPI wheel index; `python-pydantic` is not in official `termux-packages`).

---

## Release Verification & Known Limitations

- **Verified (desktop/sandbox only — Debian 12 `x86_64`, Python 3.11.2):** `pytest` (**109 passed** in 19.11s, mocked external GitHub/Telegram/updater/capture backends plus real v1.2.0 → v1.3.0 migration using a copy of the seeded v1.2.0 baseline), `node --check` on all 8 frontend JS modules + `service-worker.js`, `ruff check`, `ruff format --check` (105 files), `bandit -c pyproject.toml -r repoflux` (0 issues), `pip-audit -r requirements.txt` (0 known vulnerabilities), `bash -n scripts/*.sh`, secret scan, and wheel/sdist/archive build with `SHA256SUMS` verification.
- **Note on pytest warning:** Starlette emitted 1 `StarletteDeprecationWarning` noting `httpx` in `TestClient` (in favor of `httpx2`).
- **Not directly executed in this sandbox** (no local hardware/browsers/credentials/signing keys available): real browser UI interaction (desktop or mobile touch/PWA install), real Android Termux ARM64 installation (including `pydantic-core` compilation via Rust or TUR wheels, `Termux:API`, `termux-open-url`, Termux:Boot/wake-lock), Kali Linux host install, live headless Chromium rendering against `github.com`, live `@PostRepo_bot` Telegram uploads, LAN HTTPS reverse-proxy deployment, and `REPOFLUX_SIGNING_KEY` / `gpg` / `minisign` detached signing.
- **Termux `pydantic-core` note:** Live checks of `termux/termux-packages` and `termux-user-repository/tur` returned HTTP 404 for `python-pydantic` and `python-pydantic-core` (whereas `python-pillow` and `python-cryptography` exist). Keep `repoflux[web]` optional; see `docs/WEB_DASHBOARD.md` for `pkg install rust` or optional TUR PyPI wheels.
