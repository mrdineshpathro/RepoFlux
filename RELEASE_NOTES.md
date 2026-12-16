# RepoFlux v1.1.0 — Advanced Discovery & Automation Edition

**Release date:** 2026-12-16  
**Tag:** `v1.1.0`  
**Tagline:** *Discover. Capture. Deliver. Repeat.*  
**License:** MIT © Dinesh Pathro

RepoFlux v1.1.0 is a backwards-compatible incremental upgrade from v1.0.0 targeting **Android Termux (ARM64)** and **Kali/Debian Linux**. It adds multi-window discovery, ViralScore ranking, historical star velocity tracking, hidden gems, unified quality filtering with blocklists/allowlists, watchlists, Screenshot V2 presets, Telegram V2 (20 commands + inline action buttons), an 11-state priority queue, adaptive scheduler modes, FluxGuard self-monitoring, 5-view terminal dashboards, search/favorites/history/CSV-JSON exports, optional AES-256-GCM encrypted backups, and named GitHub token profiles.

## Upgrade & Data Safety

- Upgrading an existing v1.0.0 installation automatically migrates `config.yaml` (`config_version: 2`, preserving user values) and SQLite (`schema_version: 2`).
- Before modifying the database, RepoFlux creates a verified pre-migration SQLite backup under `backups/`.
- All previously delivered GitHub repository IDs remain permanently protected against duplicate delivery, and pending v1.0.0 screenshots/deliveries are preserved and backfilled.
- Optional encrypted credential backups require `cryptography>=42.0.0` (`pip install -e ".[security]"` or `pkg install python-cryptography` in Termux). Ordinary backups exclude `.env` credentials by default.
- Telegram repository deliveries remain strictly the genuine `1080 × 1920` (9:16) PNG screenshot and canonical GitHub repository URL.

## Highlights

- **Discovery V2:** 15 strategies + 9 v1.0.0 modes, windows `6h`/`12h`/`24h`/`48h`/`7d`/`30d`, star-range partitioning, and optional disabled-by-default `ai-tools` category.
- **ViralScore & Velocity:** 0–100 weighted scoring with logarithmic anti-legacy-star normalization and measured 6h–30d star deltas (never fabricated when prior observations are absent).
- **Hidden Gems & Quality Filter:** Detects promising smaller projects while filtering empty, archived, disabled, abandoned, unwanted-fork, tutorial-only, spam, misleading, undocumented, off-category, and mirror repos; merged SQLite/config blocklists & allowlists.
- **Watchlists:** Separate tracking of developers, organizations, repositories, topics, and keywords with explicit opt-in repeat release alerts.
- **Screenshot V2:** Presets `default`, `dark`, `light`, `repository-header`, `readme-focused`; zoom/positioning; cookie dismissal; font/header/README checks; optional browser reuse with crash recovery.
- **Telegram V2:** 20 authorized commands (`/watchlist`, `/favorites`, `/blocklist`, `/report` added), optional inline buttons, persistent offsets and callback deduplication.
- **Scheduler V2 & Queue:** `eco` (12h), `balanced` (6h), `active` (3h), `turbo` (1h), `custom` modes; daily delivery caps; battery/charging/Wi-Fi/RAM adaptation via `Termux:API` and `/proc/meminfo`; 11 explicit queue states with priority ordering.
- **FluxGuard, Dashboard V2 & Exports:** Health inspection + confirmed safe fixes (`repoflux doctor --fix`), 5 dashboard views, `search`, `favorites`, `history`, and formula-safe, secret-redacted CSV/JSON exports.
- **Tokens & Updater:** Named GitHub token profiles (`repoflux github status|test|token-update`, no automatic rotation), `.zip` + `.tar.gz` release archive extraction, and `repoflux update-history`.

## Release Artifacts

- `RepoFlux-v1.1.0.tar.gz` — Clean source tarball
- `RepoFlux-v1.1.0.zip` — Clean source ZIP archive
- `repoflux-1.1.0-py3-none-any.whl` — Python wheel
- `repoflux-1.1.0.tar.gz` — Python source distribution (sdist)
- `SHA256SUMS` — SHA-256 checksums for all artifacts
- `RELEASE_NOTES.md` — These release notes

Verify checksums before installing:

```bash
sha256sum -c SHA256SUMS
```

See [CHANGELOG.md](CHANGELOG.md) for the full technical changelog and [docs/CLI.md](docs/CLI.md) for the complete command reference.
