# Architecture

RepoFlux is structured as a modular, single-node Python application with zero heavyweight server frameworks and persistent SQLite state.

## High-Level Data Flow

```text
+-------------------------------------------------------------------------+
|                        Service Supervisor / CLI                         |
|  (single-instance flock, wake-lock, SIGTERM/SIGHUP, crash backoff)      |
+------------------------------------+------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
|                       Event-Driven Scheduler                            |
|  - immediate startup scan (unless paused)                               |
|  - persistent next_scan_at (default every 6h)                           |
|  - stop_event.wait() sleeping (no busy loops)                           |
|  - optional Telegram command polling & periodic release checks          |
+-----+------------------------------+------------------------------+-----+
      |                              |                              |
      v                              v                              v
+------------+               +---------------+              +--------------+
| Discovery  |               |  Screenshot   |              |   Telegram   |
|  Engine    |               |    Engine     |              |    Client    |
| (9 modes,  |               | (CDP / CLI /  |              | (sendDocument|
| 16 cats)   |               |  remote       |              |  PNG + URL   |
+-----+------+               |  Chromium)    |              |  only)       |
      |                      +-------+-------+              +------+-------+
      v                              |                             |
+------------+                       |                             |
|  GitHub    |                       v                             |
| REST API   |               +---------------+                     |
| (ETag, RL) |               | PNG & Page    |                     |
+-----+------+               |  Validator    |                     |
      |                      +-------+-------+                     |
      v                              |                             |
+------------------------------------+-----------------------------+------+
|                       SQLite (WAL) + File Storage                       |
|  - repositories (UNIQUE github_id)   - repository_observations          |
|  - repository_aliases (renames)      - task_queue (BEGIN IMMEDIATE)     |
|  - http_cache (ETag/Last-Modified)   - scan_runs & app_state            |
|  - repositories/<owner>_<repo>_<id>/{screenshot.png, github_link.txt}   |
+-------------------------------------------------------------------------+
```

## Module Map

| Module | Responsibility |
| --- | --- |
| `repoflux/__init__.py` | Project identity constants and dynamic version resolution (`VERSION` / metadata) |
| `repoflux/cli.py` | `argparse` CLI implementing all 30 subcommands, exit codes, and confirmations |
| `repoflux/config.py` | Config schema, defaults, migrations, validation, env overrides, `.env` loader |
| `repoflux/categories.py` | 16 default categories and `categories.yaml` registry |
| `repoflux/security.py` | Secret redaction, URL/path validation, safe tar/zip extraction, SHA-256, signatures |
| `repoflux/logger.py` | Rotating plain/JSON logging with redacting filter and formatter |
| `repoflux/database.py` | Thread-safe SQLite manager, WAL mode, atomic queue ops, dedup, online backup |
| `repoflux/migrations.py` | Forward versioned SQLite schema migrations |
| `repoflux/github_api.py` | GitHub REST API client, pagination, caching, conditional requests, rate limits |
| `repoflux/ranking.py` | Transparent weighted scorer separating measured growth vs estimated popularity |
| `repoflux/discovery.py` | Multi-mode query planner, filter pipeline, release enrichment, diversity selection |
| `repoflux/screenshot.py` | Browser detector, stdlib RFC 6455 CDP client, CLI fallback, PNG/page validators |
| `repoflux/storage.py` | Per-repo directory manager, disk checks, safe retention cleanup, ZIP export |
| `repoflux/telegram_bot.py` | Official Bot API client, strict screenshot+URL payload, uncertain-delivery handling |
| `repoflux/telegram_commands.py` | Authorized-only 16-command Telegram controller |
| `repoflux/scheduler.py` | Pipeline runner (`run_scan`, queue drainers) and event-driven daemon loop |
| `repoflux/service.py` | Background supervisor, foreground worker, Termux wake-lock, boot scripts |
| `repoflux/dashboard.py` | Cyber-themed Rich live dashboard + plain/JSON renderers |
| `repoflux/setup_wizard.py` | 10-step interactive setup wizard with hidden inputs and live validation |
| `repoflux/health.py` | `repoflux doctor` checks and status snapshot collector |
| `repoflux/backup.py` | Checksummed `.tar.gz` backup, verification, and transactional restore |
| `repoflux/updater.py` | SemVer 2.0.0 GitHub Releases updater, signature checks, atomic symlink rollback |
| `repoflux/banner.py` | Colorized / plain ASCII startup banner |
| `repoflux/utils.py` | Timezone, platform detection, backoff, formatting, POSIX `FileLock` |

## Delivery Semantics & Duplicate Prevention

- Primary deduplication identifier: **GitHub numeric repository ID (`github_id`)**. Renaming a repository updates `full_name`/`url`, records the alias in `repository_aliases`, and never re-delivers an already-handled repo.
- Every queue claim (`claim_next_task`) executes inside `BEGIN IMMEDIATE` so concurrent workers cannot claim the same task.
- **Exactly-once limitation:** The Telegram Bot API does not provide idempotency keys for `sendDocument`/`sendPhoto`. If a network failure occurs *before* sending (e.g., DNS failure or connect timeout), RepoFlux safely retries. If a failure occurs *after* upload starts (e.g., `ReadTimeout`, `RemoteDisconnected`, HTTP `502`/`504`, or process crash mid-send), RepoFlux marks the record **`uncertain`** rather than blindly resending a potential duplicate. Inspect and resolve manually with `repoflux queue list` and `repoflux queue resolve <github_id> --status delivered|retry|skip`.

## v1.1.0 Module Additions & Schema v2

v1.1.0 extends the existing modular package with eight focused modules:

- `repoflux/velocity.py` — 6h–30d historical delta calculation over `repository_observations` without fabricating missing baselines.
- `repoflux/viral_score.py` — 0–100 weighted ViralScore engine with logarithmic anti-legacy-star normalization and tier mapping.
- `repoflux/hidden_gems.py` — Query builder and evaluator for emerging, bounded-star repositories.
- `repoflux/quality_filter.py` — Unified quality/spam/mirror filter combining config and SQLite blocklists/allowlists.
- `repoflux/watchlist.py` — Standalone watchlist scanner and event recorder (separate from main discovery deduplication).
- `repoflux/platform_env.py` — Fail-safe battery/charging (`termux-battery-status`), Wi-Fi (`termux-wifi-connectioninfo`), and RAM (`/proc/meminfo`) probes.
- `repoflux/fluxguard.py` — Health inspector, bounded self-recovery, `health_events` recorder, and confirmed safe repair actions.
- `repoflux/exports.py` — Formula-safe, secret-redacted CSV/JSON history exporters and daily summary report builder.

SQLite `schema_version: 2` (`repoflux/migrations.py`) adds `delivery_queue`, `delivery_history`, `screenshot_history`, `discovery_runs`, `watchlists`, `watchlist_events`, `favorites`, `blocklists`, `scheduler_state`, `application_settings`, `update_history`, `health_events`, and `telegram_processed_callbacks`, while expanding `repositories`, `repository_observations`, and `task_queue` to track the 11-state lifecycle (`discovered`, `ranked`, `awaiting_screenshot`, `screenshot_ready`, `awaiting_delivery`, `sending`, `delivered`, `retry_scheduled`, `delivery_uncertain`, `failed`, `blocked`) and explicit priority ordering.

## Future Extensibility

Core components (discovery client, screenshot backend, notification delivery, dashboard renderer, and versioned migrations) are cleanly separated by module boundaries so future roadmap releases (local web UI in v1.2, Docker/RPi in v1.3, GitLab/Codeberg in v1.4, Discord/webhooks in v1.5, plugins in v2.0) can be added incrementally without rewriting existing storage or pipeline contracts.

---

## v1.2.0 Subpackages & Schema v3

- `repoflux/capture/` (**FluxCapture V3**): `_png.py` (Pillow + pure-Python stdlib 8-bit PNG codec), `browser.py` (isolated CDP sessions + `diagnose_browser`), `auto_scroll.py`, `full_page.py`, `stitch.py`, `vertical_split.py` (**FluxSlice**), `image_validator.py` (**FluxQuality**), `capture_resume.py`, `capture_manager.py`.
- `repoflux/packaging/` (**FluxPack**): `folder_manager.py` (date-wise `repositories/YYYY-MM-DD/<owner>_<repo>_<id>/` + legacy flat lookup), `archive_validator.py` (CRC, SHA-256, ZipSlip/symlink blocking, secret exclusion), `archive_splitter.py` (multi-part ZIPs + lossless PNG optimization), `zip_builder.py`.
- `repoflux/delivery/` (**Telegram Smart Folder Delivery V3**): `delivery_tracker.py`, `upload_resume.py`, `telegram_sender.py`, `delivery_queue.py`.
- **SQLite Schema v3** adds 7 columns on `repositories` (`capture_mode`, `full_screenshot_path`, `package_path`, `screenshot_count`, `pipeline_stage`, `link_message_id`, `archive_message_id`) and 9 tables: `capture_jobs`, `capture_pages`, `screenshot_segments`, `screenshot_validation`, `repository_packages`, `package_parts`, `delivery_components`, `upload_history`, `capture_checkpoints`.
- **18-stage pipeline:** `discovered`, `awaiting_browser`, `page_loading`, `auto_scrolling`, `full_page_capture`, `vertical_screenshot_generation`, `screenshot_validation`, `folder_creation`, `zip_packaging`, `link_delivery_pending`, `link_delivered`, `archive_delivery_pending`, `archive_delivered`, `preview_delivery_pending`, `fully_delivered`, `retry_scheduled`, `delivery_uncertain`, `failed`.

## v1.3.0 Web Dashboard & Monitoring (`Schema v4`)

- `repoflux/monitoring/` — `resources.py` (`FluxMonitor`, 2-second TTL cache) and `health.py` (`get_health_report`).
- `repoflux/web/` — `app.py` (`create_app`, `_SSEAwareGZipMiddleware`), `server.py` (`WebServiceManager`), `state.py` (`WebRuntime`, single-worker thread pool, scan lock, preview cache), `auth.py` (`AuthService`, `scrypt`, SHA-256 session tokens, lockout), `middleware.py` (`SecurityMiddleware`, `SlidingWindowRateLimiter`), `events.py` (`FluxEvents`, `WebLogHandler`), `dependencies.py`, `schemas.py`, `routes/` (18 `/api/v1/` routers + `pages.py`), `templates/` (11 Jinja2 HTML templates), and `static/` (CSS, 8 JS modules, zero-dep SVG charts, icons, PWA manifest & service worker).
- SQLite migration 4 adds `web_users`, `web_sessions`, `web_audit_log`, and `web_login_attempts` plus 9 indexes. Both CLI and web read/write the same WAL database and config without running duplicate schedulers.
