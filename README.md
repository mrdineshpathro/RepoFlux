<a id="top"></a>

<p align="center">
  <img src="assets/logo.svg" alt="RepoFlux Logo" width="700">
</p>

<h3 align="center">⚡ Discover. Capture. Deliver. Repeat. ⚡</h3>

<p align="center">
  <strong>Professional Web Dashboard &amp; Centralized Control Edition (<code>v1.3.0</code>)</strong><br>
  A lightweight, deterministic, automated GitHub repository discovery engine for <strong>Android Termux (ARM64)</strong> and <strong>Kali / Debian Linux</strong> — featuring trending &amp; hidden-gem discovery, transparent <code>ViralScore</code> ranking, genuine full-page &amp; 9:16 screenshots, verified ZIP packaging, Telegram Smart Folder Delivery, persistent duplicate prevention, an optional zero-CDN web dashboard, and verified self-updates.
</p>

<p align="center">
  <a href="VERSION"><img alt="Version v1.3.0" src="https://img.shields.io/badge/Version-v1.3.0-22d3ee?style=flat&logo=semanticrelease&logoColor=white"></a>
  <a href="LICENSE"><img alt="License MIT" src="https://img.shields.io/badge/License-MIT-22c55e?style=flat&logo=opensourceinitiative&logoColor=white"></a>
  <a href="https://github.com/mrdineshpathro/RepoFlux/actions/workflows/ci.yml"><img alt="CI Status" src="https://github.com/mrdineshpathro/RepoFlux/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/mrdineshpathro/RepoFlux/actions/workflows/codeql.yml"><img alt="CodeQL Status" src="https://github.com/mrdineshpathro/RepoFlux/actions/workflows/codeql.yml/badge.svg"></a>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-a855f7?style=flat&logo=python&logoColor=white">
  <img alt="Platform Termux ARM64 | Kali / Debian Linux" src="https://img.shields.io/badge/Platform-Termux%20ARM64%20%7C%20Kali%20%2F%20Debian-0ea5e9?style=flat&logo=linux&logoColor=white">
  <img alt="Web UI FastAPI Zero-CDN Optional" src="https://img.shields.io/badge/Web%20UI-FastAPI%20%7C%20Zero--CDN%20(Optional)-14b8a6?style=flat&logo=fastapi&logoColor=white">
  <img alt="No AI | No Root | No Docker" src="https://img.shields.io/badge/Runtime-No%20AI%20%7C%20No%20Root%20%7C%20No%20Docker-334155?style=flat">
</p>

<p align="center">
  <a href="#overview">🧭 Overview</a> •
  <a href="#whats-new">🆕 What's New</a> •
  <a href="#web-dashboard">🌐 Web Dashboard</a> •
  <a href="#features">✨ Features</a> •
  <a href="#architecture">🏗️ Architecture</a> •
  <a href="#installation">📦 Install</a> •
  <a href="#credentials">🔐 Setup</a> •
  <a href="#cli">💻 CLI</a> •
  <a href="#docs">📚 Docs</a> •
  <a href="#faq">❓ FAQ</a> •
  <a href="#roadmap">🗺️ Roadmap</a>
</p>

---

## ⚡ At a Glance

| Pillar | What You Get |
| :--- | :--- |
| 🔍 **Smart Discovery & Ranking** | **16** default categories (+ optional `ai-tools`), **15+** discovery strategies, custom `discovery.keywords`, historical star velocity tracking, and a transparent **0–100 `ViralScore`** model |
| 📸 **Genuine Visual Capture (`FluxCapture V3`)** | Isolated headless Chromium via pure-Python CDP (no Playwright glibc binaries), auto-scroll full-page capture, sequential **`1080 × 1920` (9:16)** slices (`FluxSlice`), and strict `FluxQuality` validation |
| 🗜️ **Verified Packaging (`FluxPack`)** | Date-wise per-repository folders, SHA-256-verified ZIP archives, automatic multi-part splitting, ZipSlip/symlink blocking, and strict secret exclusion |
| ✈️ **Telegram Delivery V3 (`@PostRepo_bot`)** | Canonical GitHub URL + verified ZIP archive (plus optional 9:16 media group), component-level resume, **18-stage** pipeline, `delivery_uncertain` safety, and **26** authorized remote commands |
| 🌐 **Web Dashboard (`repoflux[web]`)** | Optional **FastAPI + pure-Python Uvicorn** control center, **21** responsive routes, **15** real-data SVG charts, live SSE `FluxEvents` & logs, `FluxMonitor`, dark/light cyber theme, **zero CDN**, and optional PWA |
| 🛡️ **Security & Reliability** | Loopback-only default bind (`127.0.0.1:8080`), salted `scrypt` auth, CSRF/CSP/Origin/rate-limit guards, WAL-mode SQLite v4 deduplication, encrypted backups, and verified self-updates with rollback |

---

<a id="overview"></a>

## 🧭 Overview

**RepoFlux** continuously discovers trending, newly released, and fast-growing public GitHub repositories, scores them with a transparent configurable ranking model, filters out previously seen or delivered projects via persistent SQLite deduplication, captures genuine full-page and **`1080 × 1920` (9:16)** PNG screenshots of the actual GitHub repository pages, packages each repository into its own verified folder/ZIP, and delivers **only** the genuine capture artifacts and canonical GitHub URL to Telegram — controllable via **48 CLI commands**, **26 Telegram commands**, or the optional local **Web Dashboard**.

```text
🔍 Discover  ──▶  📊 Score  ──▶  🛡️ Filter & Dedupe  ──▶  📸 Capture & Slice  ──▶  🗜️ Pack & Hash  ──▶  ✈️ Deliver  ──▶  🌐 Monitor
```

> [!IMPORTANT]
> **What RepoFlux Does *Not* Do**
> - 🤖 **No AI model or paid API** — 100% deterministic and lightweight.
> - 📝 **No generated content** — never generates YouTube scripts, SEO titles, descriptions, hashtags, tags, voiceovers, watermarks, or synthetic thumbnails.
> - 🚫 **Never executes discovered code** — never clones, installs, or runs discovered repositories; it only reads public GitHub REST API metadata and renders public web pages in an isolated headless browser profile.
> - 📉 **No fabricated metrics** — velocity, trends, and `FluxMonitor` system stats reflect real stored observations and live telemetry (unavailable metrics are explicitly marked unavailable).

---

<a id="whats-new"></a>

## 🆕 What's New

### 🚀 v1.3.0 — Professional Web Dashboard & Centralized Control *(Latest)*

- 🌐 **Optional Lightweight Web Server (`repoflux/web/`, `repoflux[web]`)** — Powered by **FastAPI**, pure-Python **Uvicorn** (no `uvicorn[standard]`), **Pydantic**, and **Jinja2**. Exposes **18** versioned REST API routers under `/api/v1/`, allowlisted offline Markdown `/api/v1/docs`, **FluxEvents** authenticated bounded SSE stream (`/api/v1/events/stream`, **25** event types), and redacted live log stream (`/api/v1/logs/stream`). Core CLI dependencies stay minimal — no Node.js at runtime, no Docker, and no root required.
- 🎨 **Zero-CDN Offline Frontend & Optional PWA** — Locally bundled HTML5/CSS3/JS and zero-dependency responsive SVG charts (dark cyber theme default with light toggle, desktop sidebar + mobile bottom navigation bar) across **21 routes**. The optional PWA caches only public UI shell assets and `/offline` — never `/api/` responses, `/login`, or credentials — and clears caches on logout.
- 🔒 **Security by Default** — Binds strictly to **`http://127.0.0.1:8080`** unless you explicitly enable `web.allow_remote_access`, keep `authentication_required: true`, and configure an admin account. Includes mandatory first-time admin setup (no default password), salted `scrypt` password hashing, SHA-256-hashed opaque `HttpOnly`/`SameSite=Lax` sessions, progressive account lockout + IP rate cap, CSRF tokens, Host & strict Origin validation, 2 MiB body cap, per-IP rate limiting, strict CSP (`script-src 'self'`), fixed masked secret placeholders (zero secret characters returned), anti-traversal containment (`is_safe_contained_file`), and SQLite `web_audit_log`. OpenAPI docs are disabled by default (`web.expose_docs: false`) and served offline behind auth when enabled.
- 🖥️ **CLI, Monitoring & Safe Migrations** — Adds `repoflux web {start,stop,restart,status,open,logs,password-reset,enable,disable,doctor}` (sharing the exact same DB/config/services without spawning a duplicate worker or scheduler), `repoflux/monitoring/` (`FluxMonitor` + `get_health_report`), config **v3 → v4** (`web`, `monitoring`, `analytics`, `scheduler`, `discovery.keywords`), and SQLite schema **v3 → v4** (`web_users`, `web_sessions`, `web_audit_log`, `web_login_attempts`, 9 indexes) with automatic pre-migration backup.

<details>
<summary>📸 <strong>v1.2.0 — Full Repository Capture &amp; Smart Folder Delivery</strong> <em>(click to expand)</em></summary>

- **FluxCapture V3 (`repoflux/capture/`)** — Isolated headless Chromium CDP sessions, intelligent auto-scroll (dynamic height growth, lazy images, stabilization, endless-scroll guard), native full-page capture with automatic fallback to checkpointed viewport tiles and memory-bounded vertical stitching, and five capture modes (`combined` default, `full`, `vertical`, `readme`, `extended` with opt-in extra public pages).
- **FluxSlice & FluxQuality** — Sequential `1080 × 1920` (9:16) vertical PNG slices (`screenshot_001.png`, ...) with 120 px configurable overlap, smart boundary adjustment, sticky-element hiding, neutral bottom padding (never stretched), plus PNG integrity, blank/black/white, SHA-256/dHash duplicate-frame, sequence completeness, and DOM error/CAPTCHA/login validation. Includes Pillow acceleration with a pure-Python stdlib 8-bit PNG fallback.
- **FluxPack (`repoflux/packaging/`)** — Date-wise per-repository folders (`repositories/YYYY-MM-DD/<owner>_<repo>_<github_id>/`, compatible with legacy flat v1.0.0/v1.1.0 folders), verified per-repository ZIP archives (`packages/`) with SHA-256 checksums, ZipSlip/symlink blocking, strict exclusion of secrets/configs/DBs/logs, automatic multi-part splitting for oversized collections, and lossless PNG optimization without silent quality loss.
- **Telegram Smart Folder Delivery V3 (`repoflux/delivery/`)** — Message 1 sends the canonical GitHub URL only; Message 2+ sends the verified ZIP archive as a document (replying to Message 1 where supported); optional Message 3 (off by default) sends a 9:16 media group. Five modes (`folder` default, `screenshots`, `full`, `complete`, `preview`), 18-stage pipeline tracking, component-level resumable uploads, `delivery_uncertain` safety, and **26** authorized Telegram commands (adding `/capturemode`, `/deliverymode`, `/screenshots`, `/packages`, `/failed`, `/retry`).
- **New CLI, Dashboard & Termux Optimization** — `capture` (local-only default; requires `--send` and honors dedup unless `--resend`), `capture-mode`, `delivery-mode`, `screenshots [list|validate|retry]`, `packages [list|verify|rebuild]`, `queue resume|failed`, `doctor --browser`, `dashboard --capture|--packages`, `charging_only_capture`, `wifi_only_upload`, `min_free_ram_mb`, and safe automatic v1.1.0 → v1.2.0 DB/config migration with pre-migration backup. See [docs/SCREENSHOTS.md](docs/SCREENSHOTS.md).

</details>

<details>
<summary>⚙️ <strong>v1.1.0 — Advanced Discovery &amp; Automation Edition</strong> <em>(click to expand)</em></summary>

- **Discovery Engine V2** — 15+ discovery strategies (`trending`, `newly_created`, `newly_released`, `fast_growing`, `recently_updated`, `hidden_gems`, `high_potential`, `cybersecurity_popular`, `cybersecurity_emerging`, `bug_bounty`, `ethical_hacking_pentest`, `osint`, `defensive_security`, `dev_automation`, optional `ai_tools`, plus all v1.0.0 modes), configurable multi-window queries (`6h`, `12h`, `24h`, `48h`, `7d`, `30d`), and rate-limit-aware star partitioning. Includes an optional `ai-tools` category (disabled by default) alongside the 16 enabled categories.
- **ViralScore Engine (0–100)** — Transparent weighted scoring (star velocity 35%, recent activity 15%, fork growth 10%, freshness 15%, documentation 10%, releases 10%, category relevance 5%) with logarithmic anti-legacy-star normalization and five tiers (`Extreme`, `High potential`, `Promising`, `Moderate`, `Low`).
- **Historical Star Velocity Tracking** — Records periodic `repository_observations`, computes 6h/12h/24h/48h/7d/30d deltas strictly when sufficient prior observations exist (never fabricated), and classifies growth (`spike`, `rapid_growth`, `consistent_growth`, `declining`, `newly_emerging`, `insufficient_data`).
- **Hidden Gems & Quality Filter** — Dedicated hidden-gem discovery and a unified quality filter rejecting empty, archived, disabled, abandoned, unwanted-fork, tutorial-only, spam, misleading, undocumented, and duplicate-mirror repos, plus blocklists/allowlists with blocklist precedence.
- **Watchlists** — Track developers, organizations, repositories, topics, and keywords via `repoflux watchlist add|remove|list|scan|events` (repeat release alerts are explicit opt-in; never bypasses main discovery deduplication).
- **Screenshot Engine V2** — Five presets (`default`, `dark`, `light`, `repository-header`, `readme-focused`), safe browser-process reuse with crash recovery, and strict `1080 × 1920` (9:16) PNG validation.
- **Telegram V2** — Expanded remote commands (20 in v1.1.0, 26 in v1.2.0+) plus optional inline action buttons (*Open Repository*, *Save to Favorites*, *Add to Watchlist*, *Block Repository*, *Pause Discovery*, *View Status*) with persistent update offsets and duplicate callback suppression.
- **Priority Queue & Scheduler V2** — Explicit queue lifecycle states, five scheduler modes (`eco` 12h, `balanced` 6h, `active` 3h, `turbo` 1h, `custom`), daily delivery caps, and battery/charging/Wi-Fi/RAM adaptation via `Termux:API` and `/proc/meminfo`.
- **FluxGuard, Dashboard V2, Search & Exports** — Self-monitoring supervisor (`repoflux health`, `repoflux doctor --fix`), multi-view terminal dashboard, `search`, `favorites`, `history`, `queue`, and formula-safe CSV/JSON `export`.
- **Encrypted Backups, Multi-Profile GitHub Tokens & Updater V2** — Optional AES-256-GCM + Scrypt (`RFENC1`) encrypted credential backups (`repoflux[security]`), gzip log rotation, low-storage protection, named GitHub token profiles (**no automatic token rotation**), `.zip` + `.tar.gz` release support, and `repoflux update-history`.

</details>

---

<a id="web-dashboard"></a>

## 🌐 Web Dashboard *(Optional)*

The RepoFlux Web Dashboard runs locally alongside your CLI workflow and shares the **exact same** SQLite database, `config.yaml`, and `.env` — starting it never launches a second automation worker.

```bash
# 1️⃣ Install the optional web extra (or pass --with-web to scripts/install.sh)
pip install -e '.[web]'

# 2️⃣ Start the server (default bind: http://127.0.0.1:8080)
repoflux web start

# 3️⃣ Open in your browser and create your admin account on first visit
repoflux web open
```

| 🔒 Default Bind | 🎨 Theme | 📡 Live Updates | 📦 External CDNs |
| :---: | :---: | :---: | :---: |
| `http://127.0.0.1:8080` *(loopback only)* | Dark Cyber default + Light toggle | Authenticated SSE (`FluxEvents` & Logs) | **0** *(100% bundled locally)* |

<details>
<summary>🗺️ <strong>Explore all 21 Web Dashboard Routes</strong> <em>(click to expand)</em></summary>

| Section | Path | Purpose |
| :--- | :--- | :--- |
| 🏠 **Overview** | `/` | Live KPIs, service/scan status, GitHub quota refresh, quick scan trigger, and 7 real-data charts |
| 🔭 **Live Discovery** | `/discover` | Start/dry-run scans, pause/resume, edit filters/languages/custom keywords, toggle categories, view rejections |
| 📚 **Repository Library** | `/repositories` | Table/card views, search/filters/sort/pagination, copy URL, favorite, recapture, deliver (with explicit resend confirmation), block |
| 🔥 **Trending** | `/trending` | Predicted `ViralScore` separated from fastest **measured** star growth (requires ≥ 2 observations) |
| 💎 **Hidden Gems** | `/hidden-gems` | Filtered view for flagged hidden-gem repositories |
| 👀 **Watchlists** | `/watchlists` | Track developers, organizations, repositories, topics, and keywords (release alerts opt-in) |
| ⭐ **Favorites** | `/favorites` | Manage saved favorite repositories |
| 🖼️ **Screenshot Gallery** | `/screenshots` | Lazy local JPEG preview thumbnails (originals untouched), 9:16 vertical & scrollable full-page tabs, zoom/swipe/keyboard lightbox |
| 📸 **Capture Manager** | `/capture` | Manual capture for public GitHub URLs (**local-only by default**; opt-in Telegram queuing) across 5 modes |
| 🗜️ **Folders & Packages** | `/packages` | Browse contained repository folders, inspect per-file SHA-256 checksums, download/verify/rebuild ZIPs |
| ✈️ **Telegram** | `/telegram` | `@PostRepo_bot` status with masked placeholders, test connection, pause/resume, retry failed components, configure delivery mode |
| 📬 **Delivery Queue** | `/queue` | Pipeline stage counters, task priority/cancel/pause, manual reconciliation for `delivery_uncertain` |
| 📊 **Analytics** | `/analytics` | **15** SQLite-backed charts across 5 date ranges (Today, 7d, 30d, 90d, Custom) + CSV/JSON export (up to 5,000 rows) |
| ⏱️ **Scheduler** | `/scheduler` | `eco` / `balanced` / `active` / `turbo` / `custom`, timezone (`Asia/Kolkata` default), preferred hours, active days, battery/Wi-Fi toggles |
| 🩺 **System Monitor** | `/system` | OS/arch, CPU, RAM, RSS, disk, optional `Termux:API` battery/Wi-Fi, SQLite integrity/size, browser status, doctor checks |
| 📜 **Live Logs** | `/logs` | Authenticated SSE log stream, severity/module/search filters, pause/resume, redacted log download |
| ⚙️ **Settings** | `/settings` | Appearance, credential updates, password change, and validated atomic config editing |
| 💾 **Backups** | `/backups` | Create DB/full/screenshot/opt-in encrypted `.env` backups, verify, download (plaintext credential archives blocked), restore |
| 🔄 **Updates** | `/updates` | Check GitHub Releases, verify/install with confirmation (blocked during active scan/capture), rollback, history |
| 📖 **Documentation** | `/docs` | Offline allowlisted Markdown viewer for RepoFlux docs |
| ℹ️ **About** | `/about` | Version, edition, developer, license, and official links |

</details>

> [!TIP]
> See **[docs/WEB_DASHBOARD.md](docs/WEB_DASHBOARD.md)**, **[docs/WEB_API.md](docs/WEB_API.md)**, and **[docs/WEB_SECURITY.md](docs/WEB_SECURITY.md)** for full setup details, Android Termux `pydantic-core` installation options, and the complete security model.

---

<a id="features"></a>

## ✨ Key Features

### 🔍 Discovery, Ranking & Filtering
- 🗂️ **16 Default Discovery Categories (+ optional `ai-tools`)** — Ethical hacking, penetration testing, bug bounty, cybersecurity, OSINT, digital forensics, defensive security, network security, web/mobile/cloud security, security automation, developer tools, trending open-source, newly released, and potentially viral. Fully editable via `repoflux categories` or `categories.yaml`.
- 🎯 **15+ Discovery Strategies & Custom Keywords** — Multi-window queries (`6h`–`30d`), rate-limit-aware star partitioning, plus up to 20 custom `discovery.keywords` integrated into query building.
- 🐙 **Official GitHub REST API Integration** — Authenticated & unauthenticated support, classic & fine-grained public-only PAT verification, pagination (respecting GitHub's 1,000-result cap), SQLite conditional HTTP cache (`ETag` / `Last-Modified`), primary & secondary rate-limit handling, and exponential retry backoff.
- 📊 **Transparent `ViralScore` Ranking** — Clearly separates **measured** star growth across stored scans from **estimated** velocity, with logarithmic anti-legacy-star normalization and configurable weights.
- 🧹 **Quality Filter & Watchlists** — Rejects archived, disabled, empty, spam, abandoned, unwanted-fork, and duplicate-mirror repos; supports blocklists/allowlists and separate developer/org/repo/topic watchlists.

### 📸 Capture & Packaging (`FluxCapture V3`, `FluxSlice`, `FluxQuality`, `FluxPack`)
- 🌐 **Pure-Python Headless Chromium CDP** — Runs native Termux Chromium or Linux Chromium (plus optional explicit remote CDP) without glibc-only desktop Playwright binaries on Android.
- ✂️ **Full-Page & 9:16 Vertical Slicing** — Auto-scroll with lazy-image loading, resumable per-tile SHA-256 checkpoints, sequential `1080 × 1920` PNG slices with 120 px overlap, smart boundary adjustment, sticky-element hiding, and neutral bottom padding (never stretched).
- ✅ **Strict `FluxQuality` Validation** — Checks PNG chunk integrity, dimensions, blank/black/white frames, SHA-256 + 64-bit dHash duplicate similarity, sequence completeness, and blocks HTTP/login/CAPTCHA/error pages. Uses Pillow when installed with a pure-Python stdlib 8-bit PNG fallback.

| Capture Mode | Full Page (`full_repository.png`) | 9:16 Vertical Slices (`screenshots/screenshot_NNN.png`) | Extra Public Pages (`pages/*.png`) |
| :--- | :---: | :---: | :---: |
| `combined` *(default)* | ✅ | ✅ | ❌ |
| `full` | ✅ | ❌ | ❌ |
| `vertical` | ❌ | ✅ | ❌ |
| `readme` | README clip | ✅ | ❌ |
| `extended` | ✅ | ✅ | Opt-in *(off by default)* |

### ✈️ Telegram Smart Folder Delivery V3 (`@PostRepo_bot`)
- 📤 **Clean, Authentic Delivery** — Message 1 sends the canonical GitHub URL only; Message 2+ sends the verified ZIP archive as a document (replying to Message 1 where supported); optional Message 3 (off by default) sends a 9:16 media group.
- 🔁 **Resumable & Duplicate-Safe** — Tracks an **18-stage** pipeline and per-component message IDs, handles flood limits (`429 Retry-After`), and marks ambiguous post-send failures as `delivery_uncertain` for manual reconciliation instead of blindly resending duplicates.
- 🎛️ **Optional Remote Control (26 Commands)** — Disabled by default; constant-time chat ID & user ID verification; 26 allowlisted commands + optional inline action buttons; zero arbitrary shell execution.

| Delivery Mode | Behavior |
| :--- | :--- |
| `folder` *(default)* | Canonical GitHub URL → verified ZIP archive(s) as document |
| `screenshots` | Canonical GitHub URL → 9:16 vertical PNG screenshots |
| `full` | Canonical GitHub URL → full-page PNG screenshot |
| `complete` | Canonical GitHub URL → verified ZIP archive(s) + 9:16 media group |
| `preview` | Canonical GitHub URL → compact preview capture |

### 🛡️ Reliability, Automation & Self-Updates
- 🗄️ **Persistent Duplicate Prevention** — WAL-mode SQLite **v4** keyed by immutable GitHub numeric repository ID (`github_id`, survives restarts, reboots, repository renames, multi-category matches, and updates) with `BEGIN IMMEDIATE` atomic queues, automatic pre-migration backups, integrity checks, and checksummed (optionally AES-256-GCM encrypted) backup/restore.
- 🔋 **Low-Power Background Operation** — Default 4 scans/day (every 6 hours), up to 10 repos/scan (40/day), event-driven sleeping, crash-restarting supervisor, POSIX locks, Termux wake-lock, and **Termux:Boot** / Linux user `systemd` integration.
- 🖥️ **Rich Terminal Dashboard & 48 CLI Commands** — Multi-view live terminal dashboard (updates only while open), `--plain` & `--json` output modes, and a 10-step guided `repoflux setup` wizard.
- 🔄 **Verified Self-Updates & Rollback** — GitHub Releases (`stable`/`beta`), SemVer 2.0.0 comparison, HTTPS-only GitHub hosts, SHA-256 verification, fail-closed detached signature verification (`openssl`/`gpg`/`minisign`), pre-update backup, atomic symlink switching, automatic rollback on failure, and manual `repoflux rollback`.

---

<a id="architecture"></a>

## 🏗️ Architecture

```mermaid
flowchart LR
    GH["🐙 GitHub REST API"] --> DISC["🔍 Discovery & ViralScore"]
    DISC --> DB[("🗄️ SQLite WAL v4<br/>18-Stage Pipeline")]
    DB --> CAP["📸 FluxCapture V3<br/>Scroll + Full/Tiled PNG"]
    CAP --> SLICE["✂️ FluxSlice 9:16<br/>+ FluxQuality"]
    SLICE --> FS["🗂️ repositories/YYYY-MM-DD/<br/>owner_repo_id/"]
    FS --> PACK["🗜️ FluxPack Verified ZIP<br/>+ Split Parts & SHA-256"]
    PACK --> TG["✈️ Telegram V3<br/>URL → ZIP Document"]

    SCHED["⏱️ Event-Driven Scheduler<br/>& FluxGuard Supervisor"] --> DISC
    SCHED --> CAP
    SCHED --> TG

    DB <--> WEB["🌐 Optional Web Dashboard<br/>FastAPI · /api/v1 · Zero-CDN UI"]
    MON["🩺 FluxMonitor"] --> WEB
    EVT["📡 FluxEvents SSE & Logs"] --> WEB
```

See **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** for the full module map, concurrency rules, and delivery semantics.

---

<a id="installation"></a>

## 📦 Installation

### 📱 Android Termux (ARM64 — No Root Required)

Install Termux from **F-Droid** or official GitHub releases, then run:

```bash
pkg update
pkg install git python -y

git clone https://github.com/mrdineshpathro/RepoFlux.git
cd RepoFlux

bash scripts/install.sh          # Add --with-web to include the optional Web Dashboard

repoflux setup
repoflux start
```

> [!NOTE]
> **Termux Web Dashboard Note:** Live checks of `termux/termux-packages` and `termux-user-repository/tur` confirmed that `python-pydantic` and `python-pydantic-core` are not currently available as official Termux APT packages (unlike `python-pillow` and `python-cryptography`). If no prebuilt wheel matches your Termux Python ABI, install the Rust toolchain (`pkg install rust`) or use a trusted Termux-compatible wheel index — see **[docs/WEB_DASHBOARD.md](docs/WEB_DASHBOARD.md)**. Core CLI installation works without `repoflux[web]`.

### 🐧 Kali Linux / Debian

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip openssl chromium

git clone https://github.com/mrdineshpathro/RepoFlux.git
cd RepoFlux

bash scripts/install.sh --with-web   # Or omit --with-web for CLI-only

repoflux setup
repoflux start
```

### 🧩 Optional Python Extras

| Extra | Command | Includes |
| :--- | :--- | :--- |
| **Core CLI** *(default)* | `pip install -e .` | `requests`, `PyYAML`, `rich`, `tzdata` |
| **Web Dashboard** | `pip install -e '.[web]'` | `fastapi`, pure-Python `uvicorn`, `pydantic`, `jinja2` |
| **Fast Image / Thumbnails** | `pip install -e '.[image]'` | `Pillow` *(pure-Python PNG fallback exists without it)* |
| **Encrypted Backups** | `pip install -e '.[security]'` | `cryptography` *(AES-256-GCM + Scrypt `RFENC1`)* |
| **Everything** | `pip install -e '.[all]'` | `web` + `image` + `security` |

Full installation instructions, remote Chromium setup, `termux-services` / `systemd`, and the **real Android Termux smoke-test checklist** are in **[docs/INSTALLATION.md](docs/INSTALLATION.md)**.

---

<a id="credentials"></a>

## 🔐 API Credential Setup

Run `repoflux setup` for guided configuration with hidden token input, or edit `~/.local/share/repoflux/config/.env` (mode `0600`) manually:

- 🐙 **GitHub Personal Access Token *(optional, raises limit to 5,000 req/hr)*:** Create a read-only fine-grained token (*Public Repositories* read-only — no private repo or write permissions) at [github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new).
- 🤖 **Telegram Bot Token:** Create or manage your bot (`@PostRepo_bot`) via [@BotFather](https://t.me/BotFather).
- 💬 **Telegram Chat ID:** Send `/start` to your bot in Telegram, then let `repoflux setup` detect it or paste your numeric chat ID.

See **`.env.example`** for all optional variables (including `REPOFLUX_CAPTURE_MODE`, `REPOFLUX_DELIVERY_MODE`, and `REPOFLUX_WEB_*`). **Never commit real secrets:**

```dotenv
GITHUB_TOKEN=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
TELEGRAM_BOT_USERNAME=PostRepo_bot
```

---

<a id="storage"></a>

## 🗂️ Configuration & Storage Structure

Runtime data is stored privately **outside** the Git checkout at `~/.local/share/repoflux/` (override via `REPOFLUX_HOME` or `--home`). See **`config.example.yaml`** and **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)**.

```text
~/.local/share/repoflux/
├── config/
│   ├── config.yaml                  # Validated config (v4)
│   ├── categories.yaml              # Editable discovery categories
│   └── .env                         # Private tokens (mode 0600, never committed)
├── data/
│   └── repoflux.db                  # WAL-mode SQLite database (schema v4)
├── repositories/
│   └── 2026-12-16/                  # Date-wise folders (legacy flat folders supported)
│       └── owner_repository_123456/
│           ├── full_repository.png  # Genuine full-page PNG (dark theme default)
│           ├── screenshots/
│           │   ├── screenshot_001.png   # 1080 × 1920 (9:16) vertical slice
│           │   └── screenshot_002.png
│           └── github_link.txt      # Canonical https://github.com/owner/repository
├── packages/                        # Verified per-repository ZIP archives + SHA-256
├── backups/                         # Checksummed & optionally encrypted backups
├── logs/                            # Rotated, secret-redacted logs
└── tmp/                             # Capture checkpoints & lazy JPEG gallery previews
```

### 📸 Screenshot Specifications

| Property | Specification |
| :--- | :--- |
| 📐 **Slice Resolution** | `1080 × 1920` px (`9:16`), rendered at `2x` scale (`540 × 960` CSS viewport default) — never stretched |
| 🧩 **Slice Overlap** | `120` px default with optional smart boundary adjustment & sticky-element hiding |
| 🖼️ **Format** | Lossless PNG *(Pillow accelerated with pure-Python stdlib 8-bit PNG fallback)* |
| 🎨 **Theme** | GitHub dark theme by default *(optional `light`)* |
| ✅ **Validation** | PNG signature & `IHDR`/`IEND` CRCs, dimensions, luminance variance, SHA-256/dHash similarity, HTTP status, repo name visibility, and login/CAPTCHA/error rejection |

*(No fabricated sample screenshots are bundled in this repository; run `repoflux test-screenshot` or `repoflux capture --url <URL>` with a compatible Chromium browser to generate a real capture on your device.)*

---

<a id="cli"></a>

## 💻 CLI Command Reference

RepoFlux provides **48** public top-level CLI commands. Common commands are grouped below — see **[docs/CLI.md](docs/CLI.md)** for every subcommand and option.

<details open>
<summary>⚙️ <strong>Core Service &amp; Web Dashboard</strong></summary>

| Command | Description |
| :--- | :--- |
| `repoflux setup` | Run the 10-step interactive setup wizard |
| `repoflux start [--foreground]` | Start the supervised background service (or run in foreground) |
| `repoflux stop` / `restart` | Gracefully stop or restart the background service |
| `repoflux status [--json\|--plain]` | Show service, connectivity, quota, metrics, and schedule status |
| `repoflux dashboard [--overview\|--discovery\|--telegram\|--system\|--ranking\|--capture\|--packages]` | Open the live cyber-themed terminal dashboard |
| `repoflux web start\|stop\|restart\|status\|open` | Manage the optional local Web Dashboard (`--host`, `--port`, `--foreground`) |
| `repoflux web logs\|password-reset\|enable\|disable\|doctor` | Inspect redacted web logs, reset admin password (`--password-stdin`), toggle, or check readiness |
| `repoflux enable-boot` / `disable-boot [--systemd]` | Install or remove Termux:Boot script (or Linux user `systemd` unit) |
| `repoflux uninstall [--purge-data]` | Stop service & web server, remove boot script, and optionally delete data |

</details>

<details>
<summary>🔍 <strong>Discovery, Ranking, Watchlists &amp; History</strong></summary>

| Command | Description |
| :--- | :--- |
| `repoflux scan [--dry-run] [--limit N]` | Run an immediate discovery scan (or `--queue-only`) |
| `repoflux pause` / `resume` | Pause or resume scheduled discovery |
| `repoflux mode [eco\|balanced\|active\|turbo\|custom]` | View or switch adaptive scheduler mode |
| `repoflux rank` / `trending` / `hidden-gems` | Inspect top `ViralScore` repos, live trending previews, or hidden gems |
| `repoflux categories [list\|enable\|disable\|add\|remove\|reset]` | Manage discovery categories |
| `repoflux watchlist [list\|add\|remove\|scan\|events]` | Track developers, organizations, repositories, topics, and keywords |
| `repoflux favorites [list\|add\|remove]` | Manage favorite repositories |
| `repoflux blocklist [list\|add\|remove]` | Manage quality-filter blocklist and allowlist |
| `repoflux search` / `history` / `stats` / `export` | Search history, view stats, or export CSV/JSON (formula-safe) |

</details>

<details>
<summary>📸 <strong>Capture, Packaging, Queue &amp; Diagnostics</strong></summary>

| Command | Description |
| :--- | :--- |
| `repoflux capture --url <URL> [--send] [--resend]` | Manually capture a public GitHub repository (**local-only by default**) |
| `repoflux capture-mode [combined\|full\|vertical\|readme\|extended]` | View or set the default FluxCapture V3 mode |
| `repoflux delivery-mode [folder\|screenshots\|full\|complete\|preview]` | View or set the default Telegram delivery mode |
| `repoflux screenshots [list\|validate\|retry]` | Inspect, validate PNG integrity, or retry failed captures |
| `repoflux packages [list\|verify\|rebuild]` | List, verify SHA-256/ZIP integrity, or rebuild FluxPack archives |
| `repoflux queue [list\|retry\|resume\|failed\|resolve\|clear-failed]` | Inspect and reconcile persistent queues & `delivery_uncertain` items |
| `repoflux doctor [--quick] [--browser] [--fix] [--json]` | Run system, browser, and connectivity diagnostics |
| `repoflux health` / `storage` / `logs [-n 50] [--follow]` | Run FluxGuard checks, inspect disk usage, or tail redacted logs |
| `repoflux test-github` / `test-telegram [--send]` / `test-screenshot` | Verify GitHub API, Telegram bot, and Chromium capture end-to-end |

</details>

<details>
<summary>💾 <strong>Configuration, GitHub Profiles, Backups &amp; Updates</strong></summary>

| Command | Description |
| :--- | :--- |
| `repoflux config [show\|get\|set\|validate\|path]` | Manage runtime configuration (secrets hidden) |
| `repoflux github [status\|test\|token-update]` | Inspect and manage named GitHub token profiles *(no auto-rotation)* |
| `repoflux backup [--include-screenshots] [--include-secrets]` | Create a verified, checksummed (optionally encrypted) backup archive |
| `repoflux restore <archive>` | Verify and restore a backup (with automatic safety snapshot) |
| `repoflux cleanup [--dry-run] [--export-zip ...]` | Clean temp files and old *delivered* screenshots |
| `repoflux check-update [--channel stable\|beta]` | Check official GitHub Releases |
| `repoflux update [--check] [--channel ...]` | Verify and apply a newer release with automatic rollback |
| `repoflux rollback [--restore-backup]` / `update-history` | Roll back to the previous staged release or view update log |
| `repoflux version` / `repoflux --help` | Display version or full CLI help |

</details>

**Global flags:** `--home`, `-q/--quiet`, `--json`, `--plain`, `--no-color`, `--no-banner`, `-V/--version`.

---

<a id="docs"></a>

## 📚 Documentation

| Guide | Topics Covered |
| :--- | :--- |
| 🌐 **[Web Dashboard Guide](docs/WEB_DASHBOARD.md)** | Installation (incl. Termux `pydantic-core`), quick start, all 21 routes, offline & PWA usage |
| 🔌 **[Web API Reference](docs/WEB_API.md)** | REST endpoints across `/api/v1/`, SSE streams, payloads, and status codes |
| 🛡️ **[Web Security Model](docs/WEB_SECURITY.md)** | Loopback bind guard, auth, CSRF/CSP/Origin, secret isolation, containment, audit log |
| 📦 **[Installation Guide](docs/INSTALLATION.md)** | Termux ARM64, Kali/Debian, remote Chromium, boot startup & real-device smoke checklist |
| ⚙️ **[Configuration & Ranking](docs/CONFIGURATION.md)** | Full `config.yaml` (v4), `ViralScore` weights, env vars, and scheduler modes |
| 🏗️ **[Architecture Guide](docs/ARCHITECTURE.md)** | Module map, SQLite schema, concurrency, and delivery semantics |
| 📸 **[Screenshots & FluxPack](docs/SCREENSHOTS.md)** | FluxCapture V3, FluxSlice 9:16, FluxQuality validation, and ZIP packaging |
| 💻 **[CLI Reference](docs/CLI.md)** | Complete command-by-command usage and flags |
| ✈️ **[Telegram Bot Guide](docs/TELEGRAM.md)** | `@PostRepo_bot` setup, delivery modes, 26 commands, and inline action buttons |
| 🔄 **[Updating & Signing](docs/UPDATING.md)** | Release channels, SHA-256 & detached signatures, atomic upgrades, and rollback |
| 🔧 **[Troubleshooting](docs/TROUBLESHOOTING.md)** | Common browser, Termux, network, and queue recovery steps |
| 📋 **[Changelog](CHANGELOG.md)** · **[Release Notes](RELEASE_NOTES.md)** | Full version history and v1.3.0 verification notes |

> [!NOTE]
> **24/7 Android Operation:** Android Doze mode, vendor battery optimizers, and Android 12+ Phantom Process Killer restrictions can suspend or kill background processes. Uninterrupted 24/7 operation cannot be guaranteed on every Android device or ROM. Follow the battery-optimization and Termux:Boot steps in **[docs/INSTALLATION.md](docs/INSTALLATION.md)**.

---

<a id="faq"></a>

## ❓ Frequently Asked Questions

<details>
<summary><strong>🤖 Does RepoFlux require an OpenAI/Gemini API key or local LLM?</strong></summary>

No. RepoFlux is completely deterministic, lightweight, and free of AI dependencies or paid APIs.

</details>

<details>
<summary><strong>🛡️ Does RepoFlux clone or run discovered repositories?</strong></summary>

Never. It only reads public metadata from the GitHub REST API and renders the public GitHub web page inside an isolated headless browser profile.

</details>

<details>
<summary><strong>🌐 Do I have to install the Web Dashboard to use RepoFlux?</strong></summary>

No. The web dashboard is an optional extra (`repoflux[web]`). Core CLI dependencies remain minimal (`requests`, `PyYAML`, `rich`, `tzdata`), and starting the web server never duplicates the background automation worker.

</details>

<details>
<summary><strong>📱 Why doesn't RepoFlux use Playwright on Termux?</strong></summary>

Desktop Playwright bundles glibc browser binaries that are incompatible with Android Termux's bionic libc. RepoFlux communicates directly with native Termux Chromium (from `x11-repo`) or an optional remote Chromium instance using Chrome DevTools Protocol (CDP).

</details>

<details>
<summary><strong>🏷️ What happens if a repository is renamed after delivery?</strong></summary>

RepoFlux deduplicates using GitHub's immutable numeric repository ID (`github_id`), records the new name in `repository_aliases`, and does not re-send it.

</details>

<details>
<summary><strong>⚠️ Why are some Telegram deliveries marked <code>uncertain</code>?</strong></summary>

The Telegram Bot API does not guarantee exactly-once delivery. If the connection drops after an upload starts, RepoFlux refuses to blindly resend and marks the task `delivery_uncertain` for manual reconciliation via `repoflux queue resolve` or the Web Dashboard Delivery Queue.

</details>

<details>
<summary><strong>🧹 Will <code>cleanup</code> erase my duplicate history or unsent screenshots?</strong></summary>

No. Cleanup only removes screenshot files whose database record is confirmed `delivered` and older than `retention_days`. Duplicate history rows are retained permanently.

</details>

---

<a id="roadmap"></a>

## 🗺️ Roadmap

| Version | Status | Milestone |
| :---: | :---: | :--- |
| **`v1.1.0`** | ✅ Released | **Advanced Discovery & Automation Edition** — Discovery V2, `ViralScore`, velocity tracking, hidden gems, quality filter, watchlists, Screenshot V2, Telegram V2, Scheduler V2, FluxGuard, encrypted backups, and multi-profile GitHub tokens |
| **`v1.2.0`** | ✅ Released | **Full Repository Capture & Smart Folder Delivery** — FluxCapture V3, FluxSlice 9:16, FluxQuality, FluxPack verified ZIPs & splitting, Telegram Delivery V3 (26 commands, 18-stage pipeline), and SQLite/config v3 migration |
| **`v1.3.0`** | 🚀 Current | **Professional Web Dashboard & Centralized Control** — Optional FastAPI/Uvicorn web dashboard (`repoflux[web]`), 18 `/api/v1/` routers, FluxEvents SSE, FluxMonitor, zero-CDN dark/light UI (21 routes), 15 analytics charts, optional PWA, `repoflux web` CLI, and SQLite/config v4 migration |
| **`v1.4.0`** | 🔜 Planned | GitLab and Codeberg discovery, multi-source repository monitoring |
| **`v1.5.0`** | 🔜 Planned | Discord notifications, webhook delivery, multiple Telegram destinations, custom notification schedules |
| **`v2.0.0`** | 🔮 Planned | Plugin architecture, multiple user profiles, advanced repository analytics, centralized instance management |

---

<a id="testing-status"></a>

## 🧪 Platform Testing Status (`v1.3.0`)

| Target / Check | Status | Details |
| :--- | :---: | :--- |
| 🐧 **Debian 12 `x86_64` (Python 3.11.2, sandbox)** | ✅ Verified | `pytest` (**109 passed**, mocked external backends + real v1.2.0 → v1.3.0 SQLite/config migration with pre-migration backup), `node --check` (8 JS modules + `service-worker.js`), `ruff check`, `ruff format --check` (105 files), `bandit -c pyproject.toml -r repoflux` (0 issues), `pip-audit -r requirements.txt` (0 known vulnerabilities), `bash -n scripts/*.sh`, secret scan, zero-CDN check, and live loopback `repoflux web start`/`stop` smoke test |
| 🤖 **GitHub Actions CI & CodeQL** | ✅ Verified | `Lint, Test & Build` (Python **3.10, 3.11, 3.12, 3.13** + wheel asset check), `Security Scan & Dependency Audit`, and `CodeQL` (0 new alerts) |
| 📱 **Android Termux ARM64 (real device)** | ⚠️ Untested | Not executed on physical hardware — including building/installing `pydantic-core` (via Rust or TUR wheels), `x11-repo`/`chromium`, `Termux:API` telemetry, `termux-open-url`, Termux:Boot/wake-lock, and mobile PWA install. See [docs/INSTALLATION.md](docs/INSTALLATION.md) |
| 🌍 **Interactive Browsers & Live External Services** | ⚠️ Untested | Real desktop/mobile browser rendering & touch lightbox, Kali Linux live host, live headless Chromium capture against `github.com`, live `@PostRepo_bot` Telegram uploads, LAN HTTPS reverse-proxy setup, and external `gpg`/`minisign` / `REPOFLUX_SIGNING_KEY` detached signing were not executed in the sandbox |

---

<a id="support"></a>

## 👨‍💻 Developer & Support

<p align="center">
  Created and maintained by <strong>Dinesh Pathro</strong>
</p>

<p align="center">
  <a href="https://github.com/mrdineshpathro"><img alt="GitHub" src="https://img.shields.io/badge/GitHub-mrdineshpathro-181717?style=for-the-badge&logo=github&logoColor=white"></a>
  <a href="https://www.instagram.com/mr_dineshpatro"><img alt="Instagram" src="https://img.shields.io/badge/Instagram-%40mr__dineshpatro-E4405F?style=for-the-badge&logo=instagram&logoColor=white"></a>
  <a href="https://buymeacoffee.com/mrdineshpathro"><img alt="Buy Me a Coffee" src="https://img.shields.io/badge/Buy%20Me%20a%20Coffee-Support-FFDD00?style=for-the-badge&logo=buymeacoffee&logoColor=FFDD00"></a>
</p>

---

## 🤝 Contributing & License

Contributions, bug reports, and security disclosures are welcome! Please read **[CONTRIBUTING.md](CONTRIBUTING.md)**, **[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)**, and **[SECURITY.md](SECURITY.md)**.

Released under the **[MIT License](LICENSE)** © 2026 Dinesh Pathro.

<p align="center">
  <a href="#top">⬆️ Back to Top</a>
</p>

<!--
Suggested GitHub repository metadata:
Description: RepoFlux is a lightweight, automated GitHub repository discovery engine for Termux and Linux featuring trending repository detection, genuine 9:16 screenshots, Telegram delivery, intelligent ranking, persistent duplicate prevention, an optional zero-CDN web dashboard, and secure software updates.
Topics: repoflux, termux, python, automation, cybersecurity, github-api, telegram-bot, ethical-hacking, bug-bounty, osint, repository-discovery, github-trending, android, kali-linux, screenshots, sqlite, cli, fastapi, dashboard, self-updating, open-source, headless-browser
-->
