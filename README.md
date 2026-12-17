<p align="center">
  <img src="assets/logo.svg" alt="RepoFlux Logo" width="680">
</p>

<p align="center">
  <strong>Discover. Capture. Deliver. Repeat.</strong>
</p>

<p align="center">
  A lightweight, automated GitHub repository discovery engine for <strong>Android Termux (ARM64)</strong> and <strong>Kali/Debian Linux</strong> featuring trending repository detection, genuine 9:16 screenshots, Telegram delivery, transparent ranking, persistent duplicate prevention, and verified self-updates.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-22c55e.svg"></a>
  <a href="VERSION"><img alt="Version: v1.3.0" src="https://img.shields.io/badge/Version-v1.3.0-22d3ee.svg"></a>
  <img alt="Python: 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-a855f7.svg">
  <img alt="Platform: Termux ARM64 | Kali Linux" src="https://img.shields.io/badge/Platform-Termux%20ARM64%20%7C%20Kali%20Linux-0ea5e9.svg">
</p>

---

## Overview

**RepoFlux** continuously discovers trending, newly released, and potentially fast-growing public GitHub repositories, scores them with a transparent configurable ranking model, filters out previously seen/delivered projects via SQLite, captures genuine **`1080 × 1920` (9:16)** PNG screenshots of the actual GitHub repository pages, stores each repository in its own folder, and delivers **only** the screenshot and original GitHub link to Telegram.

RepoFlux requires **no AI model and no paid API**. It does **not** generate YouTube scripts, SEO titles, descriptions, hashtags, tags, voiceovers, or synthetic thumbnails, and it **never** clones, installs, or executes discovered software.

---

## What's New in v1.3.0 — Professional Web Dashboard & Centralized Control

- **Optional Lightweight Web Server (`repoflux/web/`, `repoflux[web]`)** — FastAPI + pure-Python Uvicorn + Pydantic + Jinja2 serving a versioned REST API under `/api/v1/` (18 API routers plus offline allowlisted Markdown `/api/v1/docs`), **FluxEvents** authenticated bounded SSE stream (`/api/v1/events/stream`, 25 event types), and live redacted log stream (`/api/v1/logs/stream`). Core CLI dependencies remain unchanged; no Node.js at runtime, no Docker, and no root required.
- **Zero-CDN Offline Frontend & Optional PWA** — Locally bundled HTML5/CSS3/JS and zero-dependency responsive SVG charts (dark cyber theme default with light toggle, desktop sidebar + mobile bottom nav) across 21 routes (20 nav sections plus Capture Manager): Overview, Live Discovery (with custom `discovery.keywords`), Repositories (table/card, filters/sort/pagination, explicit resend confirmation), Trending (predicted `ViralScore` vs. measured growth), Hidden Gems, Watchlists, Favorites, Screenshot Gallery (lazy JPEG previews preserving originals, scrollable full-page, lightbox with zoom/swipe/keyboard), Capture Manager (local-only default), Packages (ZIP browse/verify/rebuild & SHA-256), Telegram (`@PostRepo_bot`, masked secrets), Delivery Queue (manual `delivery_uncertain` reconciliation), Analytics (15 real-data charts, 5 date ranges including Custom, CSV/JSON export), Scheduler, System Monitor (`FluxMonitor`), Live Logs, Settings, Backups, Updates, Documentation, and About. Optional PWA caches only public UI assets and `/offline` — never API responses or credentials — and clears caches on logout.
- **Security by Default** — Binds `http://127.0.0.1:8080` only; non-loopback binding requires explicit `web.allow_remote_access: true`, `authentication_required: true`, and a configured admin password. Mandatory first-time admin setup (no default password), salted `scrypt` password hashing, SHA-256-hashed opaque `HttpOnly`/`SameSite=Lax` sessions, progressive lockout + IP rate cap, CSRF tokens, Host & strict Origin validation, 2 MiB body cap, per-IP rate limiting, strict CSP (`script-src 'self'`), secret redaction, anti-traversal containment (`is_safe_contained_file`), and SQLite audit logging. Interactive OpenAPI docs are disabled by default (`web.expose_docs: false`) and served offline behind auth when enabled.
- **CLI, Monitoring & Safe Migrations** — Added `repoflux web {start,stop,restart,status,open,logs,password-reset,enable,disable,doctor}` (never spawning a duplicate automation worker/scheduler), `repoflux/monitoring/` (`FluxMonitor` + `get_health_report`), config v3 → v4 (`web`, `monitoring`, `analytics`, `scheduler`, `discovery.keywords`), and SQLite schema v3 → v4 (`web_users`, `web_sessions`, `web_audit_log`, `web_login_attempts`) preserving all existing data and credentials. See [docs/WEB_DASHBOARD.md](docs/WEB_DASHBOARD.md), [docs/WEB_API.md](docs/WEB_API.md), and [docs/WEB_SECURITY.md](docs/WEB_SECURITY.md).

## What's New in v1.2.0 — Full Repository Capture & Smart Folder Delivery

- **FluxCapture V3 (`repoflux/capture/`)** — Isolated headless Chromium CDP sessions, intelligent auto-scroll (dynamic height growth, lazy images, stabilization, endless-scroll guard), native full-page capture with automatic fallback to checkpointed viewport tiles and memory-bounded vertical stitching, and five capture modes (`combined` default, `full`, `vertical`, `readme`, `extended` with opt-in extra public pages).
- **FluxSlice & FluxQuality** — Sequential `1080 × 1920` (9:16) vertical PNG slices (`screenshot_001.png`, ...) with 120 px configurable overlap, smart boundary adjustment, sticky-element hiding, neutral bottom padding (never stretched), plus PNG integrity, blank/black/white, SHA-256/dHash duplicate-frame, sequence completeness, and DOM error/CAPTCHA/login validation. Includes Pillow acceleration with a pure-Python stdlib 8-bit PNG fallback.
- **FluxPack (`repoflux/packaging/`)** — Date-wise per-repository folders (`repositories/YYYY-MM-DD/<owner>_<repo>_<github_id>/`, compatible with legacy flat v1.0.0/v1.1.0 folders), verified per-repository ZIP archives (`packages/`) with SHA-256 checksums, ZipSlip/symlink blocking, strict exclusion of secrets/configs/DBs/logs, automatic multi-part splitting for oversized collections, and lossless PNG optimization without silent quality loss.
- **Telegram Smart Folder Delivery V3 (`repoflux/delivery/`)** — Message 1 sends the canonical GitHub URL only; Message 2+ sends the verified ZIP archive as a document (replying to Message 1 where supported); optional Message 3 (off by default) sends a 9:16 media group. Five modes (`folder` default, `screenshots`, `full`, `complete`, `preview`), 18-stage pipeline tracking, component-level resumable uploads (never duplicating confirmed links/parts), `delivery_uncertain` safety, and 26 authorized Telegram commands (adding `/capturemode`, `/deliverymode`, `/screenshots`, `/packages`, `/failed`, `/retry`).
- **New CLI, Dashboard & Termux Optimization** — `capture` (local-only default; requires `--send` and honors dedup unless `--resend`), `capture-mode`, `delivery-mode`, `screenshots [list|validate|retry]`, `packages [list|verify|rebuild]`, `queue resume|failed`, `doctor --browser`, `dashboard --capture|--packages`, `charging_only_capture`, `wifi_only_upload`, `min_free_ram_mb`, and safe automatic v1.1.0 → v1.2.0 DB/config migration with pre-migration backup. See [docs/SCREENSHOTS.md](docs/SCREENSHOTS.md) and [RELEASE_NOTES.md](RELEASE_NOTES.md).

## What's New in v1.1.0 — Advanced Discovery & Automation Edition

- **Discovery Engine V2** — 15+ discovery strategies (`trending`, `newly_created`, `newly_released`, `fast_growing`, `recently_updated`, `hidden_gems`, `high_potential`, `cybersecurity_popular`, `cybersecurity_emerging`, `bug_bounty`, `ethical_hacking_pentest`, `osint`, `defensive_security`, `dev_automation`, optional `ai_tools`, plus all v1.0.0 modes), configurable multi-window queries (`6h`, `12h`, `24h`, `48h`, `7d`, `30d`), and rate-limit-aware star partitioning. Includes an optional `ai-tools` category (disabled by default) alongside the 16 enabled categories.
- **ViralScore Engine (0–100)** — Transparent weighted scoring (star velocity 35%, recent activity 15%, fork growth 10%, freshness 15%, documentation 10%, releases 10%, category relevance 5%) with logarithmic anti-legacy-star normalization and five tiers (`Extreme`, `High potential`, `Promising`, `Moderate`, `Low`). Scores reflect observable metadata and measured history only — never guarantees of future popularity or safety.
- **Historical Star Velocity Tracking** — Records periodic `repository_observations` (stars, forks, open issues, pushes, releases), computes 6h/12h/24h/48h/7d/30d deltas strictly when sufficient prior observations exist (never fabricated), and classifies growth (`spike`, `rapid_growth`, `consistent_growth`, `declining`, `newly_emerging`, `insufficient_data`).
- **Hidden Gems & Quality Filter** — Dedicated hidden-gem discovery (bounded stars, age, recent activity, README/releases, observed growth) and a unified quality filter rejecting empty, archived, disabled, abandoned, unwanted-fork, tutorial-only, spam, misleading, undocumented, and duplicate-mirror repos. Supports SQLite- and config-backed blocklists/allowlists (usernames, organizations, repositories, GitHub IDs, topics, keywords, languages) with blocklist precedence.
- **Watchlists (Separate from Discovery)** — Track developers, organizations, repositories, topics, and keywords via `repoflux watchlist add|remove|list|scan|events`. Repeat release alerts are explicit opt-in; never bypasses main discovery deduplication.
- **Screenshot Engine V2** — Five presets (`default`, `dark`, `light`, `repository-header`, `readme-focused`), configurable zoom/positioning, optional safe browser-process reuse with crash recovery (`close()`), font-ready & header/README checks, cookie-banner dismissal, and strict `1080 × 1920` (9:16) PNG validation. Native Termux Chromium remains preferred; credentials are never sent to remote CDP hosts.
- **Telegram V2** — 20 authorized remote commands (adding `/watchlist`, `/favorites`, `/blocklist`, `/report` plus optional inline action buttons on deliveries: *Open Repository*, *Save to Favorites*, *Add to Watchlist*, *Block Repository*, *Pause Discovery*, *View Status*) with persistent update offsets and duplicate callback suppression. Repository delivery content remains strictly the genuine 9:16 PNG screenshot and original GitHub URL.
- **Priority Queue & Scheduler V2** — 11 explicit queue lifecycle states (`discovered`, `ranked`, `awaiting_screenshot`, `screenshot_ready`, `awaiting_delivery`, `sending`, `delivered`, `retry_scheduled`, `delivery_uncertain`, `failed`, `blocked`), `delivery_queue` / `delivery_history` tables, five scheduler modes (`eco` 12h, `balanced` 6h, `active` 3h, `turbo` 1h, `custom`), daily delivery caps, and battery/charging/Wi-Fi/RAM adaptation via `Termux:API` and `/proc/meminfo`.
- **FluxGuard, Dashboard V2, Search & Exports** — Self-monitoring supervisor (`repoflux health`, `repoflux doctor --fix`), five dashboard views (`--overview`, `--discovery`, `--telegram`, `--system`, `--ranking`), `search`, `favorites`, `history`, `queue`, and formula-safe, secret-redacted CSV/JSON `export` (kept strictly separate from Telegram deliveries).
- **Encrypted Backups, Multi-Profile GitHub Tokens & Updater V2** — Optional AES-256-GCM + Scrypt (`RFENC1`) encrypted credential inclusion in backups (`pip install -e ".[security]"` or Termux `python-cryptography`), gzip log rotation, low-storage protection preserving pending screenshots/favorites/duplicate history, named GitHub token profiles (`repoflux github status|test|token-update`, **no automatic token rotation**), `.zip` + `.tar.gz` release support, and `repoflux update-history`.
- **Safe In-Place v1.0.0 Upgrade** — SQLite schema v2 migration runs automatically with a verified pre-migration backup, preserving all previously delivered `github_id` values and user settings.

## Key Features

- **16 Configurable Discovery Categories** — Ethical hacking, penetration testing, bug bounty, cybersecurity, OSINT, digital forensics, defensive security, network security, web application security, mobile application security, cloud security, security automation, developer tools, trending open-source, newly released, and potentially viral. Add, edit, enable, or disable categories via `repoflux categories` or `categories.yaml`.
- **9 Discovery Modes** — `daily_trending`, `weekly_trending`, `monthly_trending`, `recently_created`, `recently_updated`, `fast_growing`, `most_starred`, `newly_released`, and `category`.
- **Official GitHub REST API Integration** — Authenticated & unauthenticated support, classic & fine-grained public-only PAT verification, pagination (respecting the 1,000-result cap), SQLite conditional HTTP cache (`ETag` / `Last-Modified`), primary & secondary rate-limit handling, and exponential retry backoff.
- **Transparent Ranking Engine** — Configurable weights combining stars, **measured** star growth across stored scans, **estimated** velocity (explicitly distinguished from measured growth), age, forks, recent pushes, release activity, category relevance, and metadata quality.
- **Genuine 9:16 Screenshot Engine** — Native headless Chromium via a lightweight pure-Python Chrome DevTools Protocol (CDP) client (plus CLI fallback and optional remote Chromium CDP backend). Captures `1080 × 1920` PNG in dark (default) or light theme, verifies PNG CRC/dimensions, rejects blank/uniform images, login redirects, CAPTCHAs, and browser error pages, and cleans up isolated browser profiles automatically. Avoids glibc-only desktop Playwright binaries on Android.
- **Strict Telegram Delivery (`@PostRepo_bot`)** — Sends **only** the genuine screenshot (as a lossless PNG document by default) and the canonical clickable GitHub repository URL. Handles flood limits (`429 Retry-After`) and marks ambiguous post-send failures as `uncertain` instead of blindly resending duplicates.
- **Optional Telegram Remote Control** — Disabled by default; constant-time chat ID & user ID verification; 16 allowlisted commands; zero arbitrary shell execution.
- **Persistent Duplicate Prevention** — WAL-mode SQLite keyed by unique GitHub repository ID (survives restarts, reboots, repository renames, multi-category matches, updates, and outages) with `BEGIN IMMEDIATE` atomic retry queues, migrations, integrity checks, and checksummed backup/restore.
- **Organized Folder Management** — Saves each selected repository into `repositories/<owner>_<repository>_<id>/{screenshot.png, github_link.txt}`. Optional retention cleanup removes *only* delivered screenshots while preserving unsent files and duplicate history.
- **Low-Power Background Operation** — Default 4 scans/day (every 6 hours), max 10 repos/scan (up to 40/day), immediate startup scan, event-driven sleeping, crash-restarting supervisor, POSIX lock, Termux wake-lock, and **Termux:Boot** integration.
- **Cyber-Themed Terminal Dashboard & Full CLI** — Rich live dashboard (updates only while open), plain-text & JSON modes, 10-step setup wizard (`repoflux setup`), and 30 CLI commands.
- **Verified Self-Updates & Rollback** — GitHub Releases (`stable`/`beta`), SemVer 2.0.0 comparison, HTTPS-only GitHub hosts, SHA-256 verification, fail-closed detached signature verification (`openssl`/`gpg`/`minisign`), pre-update backup, atomic symlink switching, automatic rollback on failure, and manual `repoflux rollback`.

---

## Architecture

```mermaid
flowchart LR
    GH[GitHub REST API] --> DISC[Discovery & ViralScore]
    DISC --> DB[(SQLite WAL v3\n18-Stage Pipeline)]
    DB --> CAP[FluxCapture V3\nScroll + Full/Tiled PNG]
    CAP --> SLICE[FluxSlice 9:16\n+ FluxQuality]
    SLICE --> FS[repositories/YYYY-MM-DD/\nowner_repo_id/]
    FS --> PACK[FluxPack Verified ZIP\n+ Split Parts]
    PACK --> TG[Telegram V3\nURL -> ZIP Document]
    SCHED[Event-Driven Scheduler\n& Supervisor] --> DISC
    SCHED --> SHOT
    SCHED --> TG
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full module map and concurrency/delivery model.

---

## Installation

### Android Termux (ARM64 — No Root Required)

Install Termux from F-Droid or official GitHub releases, then run:

```bash
pkg update
pkg install git python -y

git clone https://github.com/mrdineshpathro/RepoFlux.git
cd RepoFlux

bash scripts/install.sh

repoflux setup
repoflux start
```

### Kali Linux / Debian

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip openssl chromium

git clone https://github.com/mrdineshpathro/RepoFlux.git
cd RepoFlux

bash scripts/install.sh

repoflux setup
repoflux start
```

Full installation instructions, remote Chromium configuration, `termux-services` setup, and the **real Android Termux smoke-test checklist** are in [docs/INSTALLATION.md](docs/INSTALLATION.md).

---

## API Credential Setup

Run `repoflux setup` for guided configuration with hidden token input, or edit `~/.local/share/repoflux/config/.env` (mode `0600`) manually:

- **GitHub Personal Access Token:** Create a read-only fine-grained token (*Public Repositories* read-only — no private repo or write permissions required) at [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new).
- **Telegram Bot Token:** Create or manage your bot (`@PostRepo_bot`) via [@BotFather](https://t.me/BotFather).
- **Telegram Chat ID:** Send `/start` to your bot in Telegram, then let `repoflux setup` detect it or paste your numeric chat ID.

See `.env.example` (never commit real secrets):

```dotenv
GITHUB_TOKEN=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
TELEGRAM_BOT_USERNAME=PostRepo_bot
```

---

## Configuration & Storage Structure

Runtime data is stored privately **outside** the Git checkout at `~/.local/share/repoflux/` (override via `REPOFLUX_HOME` or `--home`). See `config.example.yaml` and [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

Captured repositories are organized individually:

```text
~/.local/share/repoflux/repositories/
├── owner_repository_123456/
│   ├── screenshot.png      # Genuine 1080 × 1920 PNG (dark theme by default)
│   └── github_link.txt     # Canonical https://github.com/owner/repository
└── owner_another-repository_789012/
    ├── screenshot.png
    └── github_link.txt
```

### Screenshot Specifications

- **Resolution:** `1080 × 1920` px (`9:16`), rendered at `2x` scale (`540 × 960` CSS viewport by default) for crisp typography without stretching.
- **Format:** Lossless PNG, sent via Telegram `sendDocument` by default.
- **Theme:** GitHub dark theme by default (optional `light`).
- **Validation:** Verifies PNG signature, `IHDR`/`IEND` CRCs, exact dimensions, pixel luminance variance (rejects blank screens), HTTP status, repository name visibility, and blocks login/CAPTCHA/error pages.
- *(No fabricated sample screenshots are bundled in this repository; run `repoflux test-screenshot` with a compatible Chromium browser to generate a real capture on your device.)*

---

## CLI Command Reference

| Command | Description |
| --- | --- |
| `repoflux setup` | Run the 10-step interactive setup wizard |
| `repoflux start [--foreground]` | Start the supervised background service (or run in foreground) |
| `repoflux stop` | Stop the running service gracefully |
| `repoflux restart` | Restart the service |
| `repoflux status [--json\|--plain]` | Show service, connectivity, quota, metrics, and schedule status |
| `repoflux dashboard [--refresh 5]` | Open the live cyber-themed terminal dashboard |
| `repoflux scan [--dry-run] [--limit N]` | Run an immediate discovery scan (or `--queue-only`) |
| `repoflux pause` / `repoflux resume` | Pause or resume scheduled discovery |
| `repoflux logs [-n 50] [--follow]` | Inspect or tail `main`, `service`, or `boot` logs (redacted) |
| `repoflux stats [--json]` | Show discovery, delivery, duplicate, and storage statistics |
| `repoflux config [show\|get\|set\|validate\|path]` | Manage runtime configuration (secrets hidden) |
| `repoflux categories [list\|enable\|disable\|add\|remove\|reset]` | Manage discovery categories |
| `repoflux queue [list\|retry\|resolve\|clear-failed]` | Inspect and reconcile persistent queues & `uncertain` deliveries |
| `repoflux doctor [--quick] [--json]` | Run comprehensive diagnostics |
| `repoflux test-github` | Verify GitHub auth, quota, and sample search |
| `repoflux test-telegram [--send]` | Verify Telegram bot token, chat access, and optional probe |
| `repoflux test-screenshot [--url ...]` | Verify Chromium and capture a test `1080 × 1920` PNG |
| `repoflux enable-boot [--systemd]` | Install Termux:Boot script (or Linux user `systemd` unit) |
| `repoflux disable-boot [--systemd]` | Remove boot startup integration |
| `repoflux backup [--include-screenshots] [--include-secrets]` | Create a verified, checksummed backup archive |
| `repoflux restore <archive>` | Verify and restore a backup (with automatic safety snapshot) |
| `repoflux cleanup [--dry-run] [--export-zip ...]` | Clean temp files and old *delivered* screenshots |
| `repoflux check-update [--channel stable\|beta]` | Check official GitHub Releases |
| `repoflux update [--check] [--channel ...]` | Verify and apply a newer release with automatic rollback |
| `repoflux rollback [--restore-backup]` | Roll back to the previous staged release |
| `repoflux version` | Display the installed RepoFlux version |
| `repoflux uninstall [--purge-data]` | Stop service, remove boot script, and optionally delete data |
| `repoflux --help` | Display full CLI help |

Global flags: `--home`, `-q/--quiet`, `--json`, `--plain`, `--no-color`, `--no-banner`, `-V/--version`.

---

## Telegram, Boot, Updates & Troubleshooting Docs

- [Web Dashboard Guide](docs/WEB_DASHBOARD.md)
- [Web API Reference](docs/WEB_API.md)
- [Web Security Model](docs/WEB_SECURITY.md)
- [Installation & Android Termux Smoke-Test Checklist](docs/INSTALLATION.md)
- [Configuration & Ranking Reference](docs/CONFIGURATION.md)
- [Architecture & Delivery Semantics](docs/ARCHITECTURE.md)
- [Screenshots, FluxSlice & FluxPack Guide](docs/SCREENSHOTS.md)
- [CLI Reference](docs/CLI.md)
- [Telegram Bot & Remote Control Guide](docs/TELEGRAM.md)
- [Updating, Signing & Rollback Guide](docs/UPDATING.md)
- [Troubleshooting Guide](docs/TROUBLESHOOTING.md)

> **24/7 Operation Note:** Android Doze mode, vendor battery optimizers, and Android 12+ Phantom Process Killer restrictions can suspend or kill background processes. Uninterrupted 24/7 operation cannot be guaranteed on every Android device or ROM. Follow the battery-optimization and Termux:Boot steps in [docs/INSTALLATION.md](docs/INSTALLATION.md).

---

## Frequently Asked Questions

**Does RepoFlux require an OpenAI/Gemini API key or local LLM?**
No. RepoFlux is completely deterministic, lightweight, and free of AI dependencies.

**Does RepoFlux clone or run discovered repositories?**
Never. It only reads public metadata from the GitHub REST API and renders the public GitHub web page inside an isolated headless browser profile.

**Why doesn't RepoFlux use Playwright on Termux?**
Desktop Playwright bundles glibc browser binaries that are incompatible with Android Termux's bionic libc. RepoFlux communicates directly with native Termux Chromium (from `x11-repo`) or an optional remote Chromium instance using Chrome DevTools Protocol (CDP).

**What happens if a repository is renamed after delivery?**
RepoFlux deduplicates using GitHub's immutable numeric repository ID (`github_id`), records the new name in `repository_aliases`, and does not re-send it.

**Why are some Telegram deliveries marked `uncertain`?**
The Telegram Bot API does not guarantee exactly-once delivery. If the connection drops after an upload starts, RepoFlux refuses to blindly resend and marks the task `uncertain` for manual reconciliation via `repoflux queue resolve`.

**Will `cleanup` erase my duplicate history or unsent screenshots?**
No. Cleanup only removes `screenshot.png` files whose database record is confirmed `delivered` and older than `retention_days`. Duplicate history rows are retained permanently.

---

## Roadmap

- **v1.1.0 (Released — Advanced Discovery & Automation Edition):** Discovery V2 (15 strategies & 6 windows), ViralScore, star velocity tracking, hidden gems, quality filter with blocklists/allowlists, watchlists, Screenshot V2 presets & browser reuse, Telegram V2 (20 commands & inline action buttons), 11-state priority queue, adaptive Scheduler V2 modes, FluxGuard, 5-view dashboard, search/favorites/history/CSV-JSON export, encrypted backups, and multi-profile GitHub tokens.
- **v1.2.0 (Released — Full Repository Capture & Smart Folder Delivery):** FluxCapture V3, FluxSlice 9:16 vertical slicing, FluxQuality validation, FluxPack per-repository verified ZIP archives & splitting, Telegram Smart Folder Delivery V3 (26 commands, 18-stage pipeline, component-level resume), and SQLite/config v3 migration.
- **v1.3.0 (Current — Professional Web Dashboard & Centralized Control):** Optional FastAPI/Uvicorn web dashboard (`repoflux[web]`), versioned `/api/v1/` REST API, FluxEvents SSE streams, FluxMonitor, zero-CDN dark/light responsive UI (20 nav sections + Capture Manager), 15 real-data analytics charts, optional PWA, `repoflux web` CLI lifecycle commands, and SQLite/config v4 migration.
- **v1.4.0:** GitLab and Codeberg discovery, multi-source repository monitoring.
- **v1.5.0:** Discord notifications, webhook delivery, multiple Telegram destinations, custom notification schedules.
- **v2.0.0:** Plugin architecture, multiple user profiles, advanced repository analytics, centralized instance management.

---

## Platform Testing Status (v1.3.0)

- **Automated tests & static checks (Debian 12 `x86_64`, Python 3.11.2, desktop/sandbox only):** Passed — `pytest` (**109 passed**, including all 92 v1.0.0–v1.2.0 tests plus 17 new `tests/web/` suites covering `scrypt` hashing, first-time setup, `HttpOnly`/`SameSite=Lax` sessions, SHA-256 token storage, lockout/expiration, CSRF, Host/Origin validation, 413 body limit, 429 rate limit, security headers, offline auth-gated OpenAPI docs, path-traversal/symlink escape blocking, secret redaction in settings/Telegram/logs/events, all 18 `/api/v1/` routers, 15 analytics series + custom date range + CSV/JSON export, gallery JPEG previews preserving original PNGs, local-only manual capture, duplicate/uncertain delivery guards & resolution, encrypted/plaintext backup download guards, update/rollback guards, FluxEvents SSE live & reconnect replay, all 21 offline HTML pages with zero inline scripts/CDN, PWA manifest/service worker, `discovery.keywords`, `repoflux web` CLI lifecycle & non-loopback bind guard, and real v1.2.0 → v1.3.0 SQLite/config migration against a seeded v1.2.0 baseline with pre-migration backup), `node --check` (all 8 JS modules + `service-worker.js`), `ruff check`, `ruff format --check` (105 files), `bandit -c pyproject.toml -r repoflux` (0 issues), `pip-audit -r requirements.txt` (0 known vulnerabilities), `bash -n scripts/*.sh`, secret scan, and v1.3.0 release artifact build (`RepoFlux-v1.3.0.{tar.gz,zip}`, wheel, sdist, `SHA256SUMS`, `RELEASE_NOTES.md`) with wheel asset verification.
- **Android Termux ARM64 (real device):** Not executed on physical hardware. In particular, building/installing `pydantic-core` on Termux (via `pkg install rust` or an optional TUR PyPI wheel index), `x11-repo`/`chromium`, `Termux:API` battery/Wi-Fi commands, `termux-open-url`, Termux:Boot/wake-lock, and mobile PWA install prompts have **not** been tested on a real phone. Complete the smoke-test checklist in [docs/INSTALLATION.md](docs/INSTALLATION.md) and see [docs/WEB_DASHBOARD.md](docs/WEB_DASHBOARD.md).
- **Real browser rendering, Kali Linux live host, live headless Chromium capture against `github.com`, live `@PostRepo_bot` Telegram uploads, LAN HTTPS reverse-proxy setup, and external `gpg`/`minisign` or `REPOFLUX_SIGNING_KEY` signing:** Not executed in this sandbox environment.

---

## Developer & Support

- **Developer:** Dinesh Pathro
- **GitHub:** [https://github.com/mrdineshpathro](https://github.com/mrdineshpathro)
- **Instagram:** [https://www.instagram.com/mr_dineshpatro](https://www.instagram.com/mr_dineshpatro)
- **Support:** [https://buymeacoffee.com/mrdineshpathro](https://buymeacoffee.com/mrdineshpathro)

---

## Contributing & License

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and [SECURITY.md](SECURITY.md).

Released under the [MIT License](LICENSE) © 2026 Dinesh Pathro.

<!--
Suggested GitHub repository metadata:
Description: RepoFlux is a lightweight, automated GitHub repository discovery engine for Termux and Linux featuring trending repository detection, genuine 9:16 screenshots, Telegram delivery, intelligent ranking, persistent duplicate prevention and secure software updates.
Topics: repoflux, termux, python, automation, cybersecurity, github-api, telegram-bot, ethical-hacking, bug-bounty, osint, repository-discovery, github-trending, android, kali-linux, screenshots, sqlite, cli, self-updating, open-source, headless-browser
-->
