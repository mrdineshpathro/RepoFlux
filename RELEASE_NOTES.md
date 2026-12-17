# RepoFlux v1.2.0 — Full Repository Capture & Smart Folder Delivery

**Release date:** 2026-12-16  
**Developer:** Dinesh Pathro ([GitHub](https://github.com/mrdineshpathro) · [Instagram](https://www.instagram.com/mr_dineshpatro) · [Buy Me a Coffee](https://buymeacoffee.com/mrdineshpathro))  
**Repository:** https://github.com/mrdineshpathro/RepoFlux  
**Tagline:** *Discover. Capture. Deliver. Repeat.*

> RepoFlux v1.2.0 is an incremental upgrade from v1.1.0. All existing discovery, ViralScore ranking, hidden gems, quality filtering, watchlists, favorites, blocklists, adaptive scheduling, duplicate prevention, FluxGuard, and secure update workflows are preserved.

---

## Highlights

### 1. FluxCapture V3 (`repoflux/capture/`)
- Isolated headless Chromium CDP sessions (`browser.py`) with dark/light theme emulation, private-network/redirect SSRF blocking, and optional remote Chromium when explicitly configured.
- Intelligent auto-scroll (`auto_scroll.py`) that tracks dynamic height growth, triggers lazy `<img>` loading, waits for layout stabilization, returns to top, and enforces `max_page_height` / `max_capture_duration_seconds` without silently truncating long pages.
- Native full-page capture with automatic fallback to ordered, disk-backed, checkpointed viewport tiles and memory-bounded vertical stitching (`full_page.py`, `stitch.py`). When a single PNG exceeds texture/pixel caps, ordered slices are retained and stream-sliced directly.
- Five capture modes: `combined` (default), `full`, `vertical`, `readme`, and `extended` (opt-in extra public pages: `releases`, `contributors`, `license`, `wiki`, `docs`).
- **FluxSlice** (`vertical_split.py`): sequential `1080×1920` (9:16) PNGs (`screenshot_001.png`, ...) with configurable overlap (120 px default), smart low-variance boundary adjustment, sticky/fixed header hiding, and neutral bottom padding on the final slice (never stretched).
- **FluxQuality** (`image_validator.py`): PNG chunk integrity, dimensions, blank/black/white detection, SHA-256 + dHash duplicate-frame detection, sequence completeness, and DOM error/rate-limit/CAPTCHA/login checks. Invalid screenshots are never delivered.
- Resumable capture checkpoints (`capture_resume.py`) with automatic recapture when URL, dimensions, theme, mode, or page content fingerprint changes.
- Fast Pillow path (`pip install 'repoflux[image]'` or `pkg install python-pillow`) with an automatic pure-Python stdlib 8-bit PNG fallback (`_png.py`) protected against zlib decompression bombs.

### 2. FluxPack (`repoflux/packaging/`)
- Date-wise isolated repository folders (`<data_dir>/repositories/YYYY-MM-DD/<owner>_<repo>_<github_id>/`) containing `github_link.txt`, `full_repository.png`, and `screenshots/screenshot_NNN.png` (while preserving automatic lookup of legacy v1.0.0/v1.1.0 flat folders).
- Per-repository verified ZIP archives under `<data_dir>/packages/` preserving the single top-level repository folder, SHA-256 checksums, atomic writes, anti-traversal (ZipSlip) checks, symlink rejection, and strict exclusion of `.env`, configs, SQLite databases, logs, and temp files. PNGs are stored uncompressed by default (`store_png_uncompressed: true`) to save Termux CPU/battery.
- Pre-upload size checks with automatic splitting of oversized collections into independently valid `_part_001.zip`, `_part_002.zip`, ... archives. Oversized single PNGs attempt lossless optimization first and refuse to silently reduce quality or drop content.

### 3. Telegram Smart Folder Delivery V3 (`repoflux/delivery/`)
- **Message 1:** Canonical GitHub repository URL only (no generated captions, hashtags, or metadata).
- **Message 2+:** Verified ZIP archive part(s) sent as uncompressed Telegram documents, replying to Message 1 when supported.
- **Optional Message 3 (off by default):** 9:16 screenshot media group (2–10 items per batch).
- Five delivery modes: `folder` (default), `screenshots`, `full`, `complete`, and `preview`.
- 18-stage pipeline tracking and per-component message-ID persistence: retries resume only remaining unsent components, never duplicating already-confirmed links or archive parts. Ambiguous post-send network errors are recorded as `delivery_uncertain` instead of blindly resending.
- Six new authorized Telegram management commands (26 total): `/capturemode`, `/deliverymode`, `/screenshots`, `/packages`, `/failed`, `/retry` (plus updated `/storage`).

### 4. CLI, Dashboard, Migrations & Termux Optimization
- New CLI commands & flags: `capture` (local-only by default; requires `--send` and honors dedup unless `--resend`), `capture-mode`, `delivery-mode`, `screenshots [list|validate|retry]`, `packages [list|verify|rebuild]`, `queue resume|failed`, `doctor --browser`, `dashboard --capture|--packages`.
- Automatic schema v2 → v3 migration with verified pre-migration online SQLite backup, 9 new tables, 7 new `repositories` columns, and automatic preservation of all previously delivered repository IDs (`pipeline_stage = 'fully_delivered'`). Config v2 → v3 migration preserves all user settings and carries `wifi_only` → `wifi_only_upload` and `charging_only` → `charging_only_capture`.
- Termux-friendly defaults: concurrency 1, sequential capture/packaging/upload, `charging_only_capture`, `wifi_only_upload`, `min_free_ram_mb`, FluxGuard recovery of interrupted captures and orphaned `.zip.tmp.*` files.

---

## Release Verification & Known Limitations

- Verified in an isolated Debian 12 x86_64 sandbox (Python 3.11.2) using mocked GitHub/Telegram APIs, fake CDP browser sessions, both Pillow 13.0.0 and forced stdlib PNG fallback paths, real v1.1.0 → v1.2.0 SQLite/config migration, `ruff`, `bandit`, `pip-audit`, and `bash -n`.
- **Not directly executed in this sandbox** (no local hardware/binaries/credentials available): live headless Chromium rendering against `github.com`, real Android Termux (`Termux:API` battery/Wi-Fi/Chromium), Kali Linux host install, live `@PostRepo_bot` uploads, and `REPOFLUX_SIGNING_KEY` detached signing.
