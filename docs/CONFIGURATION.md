# Configuration Reference

RepoFlux keeps all runtime configuration and secrets **outside** the Git repository under:

```text
~/.local/share/repoflux/    (override with REPOFLUX_HOME or --home)
├── config/
│   ├── config.yaml         # Non-secret settings (mode 0600)
│   ├── .env                # Private API credentials (mode 0600)
│   ├── categories.yaml     # Configurable discovery categories
│   └── trusted-keys/       # Release signing public keys
├── data/repoflux.db        # SQLite database (WAL mode)
├── repositories/           # Per-repository screenshot + github_link.txt
├── logs/                   # repoflux.log, service.log, boot.log
├── backups/                # Checksummed backup archives
├── releases/               # Versioned staged updates (current/previous)
├── run/                    # PID and lock files
└── tmp/                    # Ephemeral browser profiles and downloads
```

## Private Credentials (`.env`)

Never commit `.env` to Git. Public template is in `.env.example`:

```dotenv
GITHUB_TOKEN=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
TELEGRAM_BOT_USERNAME=PostRepo_bot
# Optional: comma-separated Telegram user IDs allowed to run remote commands
# TELEGRAM_AUTHORIZED_USER_IDS=
```

## Main Configuration (`config.yaml`)

See `config.example.yaml` for all defaults. Key sections:

| Section | Key | Default | Description |
| --- | --- | --- | --- |
| `application` | `timezone` | `Asia/Kolkata` | IANA timezone for display and logs |
| `discovery` | `scan_interval_seconds` | `21600` | Seconds between scans (6h = 4 scans/day) |
| `discovery` | `max_repositories_per_scan` | `10` | Max repos selected per scan (≤40/day at default) |
| `discovery` | `minimum_stars` | `10` | Minimum stargazers filter |
| `discovery` | `exclude_forks` | `true` | Skip forked repositories |
| `discovery` | `exclude_archived` | `true` | Skip archived repositories |
| `discovery` | `exclude_disabled` | `true` | Skip disabled repositories |
| `discovery` | `exclude_empty` | `true` | Skip empty repositories (`size == 0`) |
| `discovery` | `modes` | All 9 modes | Enabled discovery strategies |
| `discovery` | `languages` / `topics` | `[]` | Optional global inclusion filters |
| `ranking` | `weights.*` | Balanced | Configurable non-negative ranking weights |
| `screenshot` | `width` / `height` | `1080` / `1920` | Output PNG resolution (9:16) |
| `screenshot` | `device_scale_factor` | `2` | CSS viewport scaling (`540×960 @ 2x = 1080×1920`) |
| `screenshot` | `theme` | `dark` | `dark` or `light` |
| `screenshot` | `concurrency` | `1` | Simultaneous browser captures (1 recommended on Android) |
| `screenshot` | `backend` | `auto` | `auto`, `cdp`, `cli`, or `remote` |
| `screenshot` | `browser_executable` | `null` | Custom path to Chromium binary |
| `screenshot` | `remote_url` | `null` | Remote Chromium CDP endpoint (`http(s)://` or `ws(s)://`) |
| `screenshot` | `no_sandbox` | `auto` | `auto` enables `--no-sandbox` on Termux/containers/root |
| `telegram` | `enabled` | `true` | Enable Telegram delivery |
| `telegram` | `remote_commands` | `false` | Enable authorized remote management commands |
| `telegram` | `send_as_document` | `true` | Send lossless PNG document (preserves `1080×1920`) |
| `storage` | `repositories_dir` | `null` | Custom output path (default `~/.local/share/repoflux/repositories`) |
| `storage` | `retention_days` | `30` | Age threshold for cleaning *delivered* screenshots |
| `storage` | `automatic_cleanup` | `false` | Automatically delete old delivered screenshots |
| `service` | `automatic_restart` | `true` | Supervisor restarts crashed worker with backoff |
| `service` | `wake_lock` | `true` | Acquire `termux-wake-lock` on Termux |
| `updates` | `channel` | `stable` | `stable` or `beta` |
| `updates` | `automatic_check` | `true` | Periodically check GitHub Releases |
| `updates` | `automatic_install` | `false` | Never auto-install unless explicitly enabled |
| `updates` | `require_signature` | `true` | Fail closed if detached signature cannot be verified |
| `logging` | `level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `logging` | `rotation` | `true` | Rotating file logs (5 MiB × 5) |
| `logging` | `json_format` | `false` | Emit JSON-lines to log file |

## Environment Variable Overrides

All credentials and common config keys can be overridden via environment variables:

- `REPOFLUX_HOME`
- `REPOFLUX_TIMEZONE`
- `REPOFLUX_SCAN_INTERVAL_SECONDS`
- `REPOFLUX_MAX_REPOS_PER_SCAN`
- `REPOFLUX_MINIMUM_STARS`
- `REPOFLUX_DISCOVERY_ENABLED`
- `REPOFLUX_EXCLUDE_FORKS`
- `REPOFLUX_SCREENSHOT_ENABLED`
- `REPOFLUX_SCREENSHOT_THEME`
- `REPOFLUX_SCREENSHOT_BACKEND`
- `REPOFLUX_SCREENSHOT_TIMEOUT`
- `REPOFLUX_SCREENSHOT_CONCURRENCY`
- `REPOFLUX_BROWSER_EXECUTABLE`
- `REPOFLUX_REMOTE_BROWSER_URL`
- `REPOFLUX_NO_SANDBOX`
- `REPOFLUX_TELEGRAM_ENABLED`
- `REPOFLUX_TELEGRAM_REMOTE_COMMANDS`
- `REPOFLUX_TELEGRAM_SEND_AS_DOCUMENT`
- `REPOFLUX_REPOSITORIES_DIR`
- `REPOFLUX_RETENTION_DAYS`
- `REPOFLUX_AUTOMATIC_CLEANUP`
- `REPOFLUX_WAKE_LOCK`
- `REPOFLUX_UPDATE_CHANNEL`
- `REPOFLUX_TRUSTED_KEY_PATH`
- `REPOFLUX_AUTO_UPDATE_CHECK`
- `REPOFLUX_AUTO_UPDATE_INSTALL`
- `REPOFLUX_LOG_LEVEL`
- `REPOFLUX_LOG_JSON`

## Managing Config & Categories from CLI

```bash
repoflux config show
repoflux config validate
repoflux config get discovery.scan_interval_seconds
repoflux config set discovery.minimum_stars 25

repoflux categories list
repoflux categories disable developer-tools
repoflux categories enable developer-tools
repoflux categories add rust-sec --name "Rust security" --topics "rust,security" --languages "Rust"
repoflux categories remove rust-sec --yes
```

## Managing Ranking Weights

Edit `ranking.weights` in `config.yaml` (or use `repoflux config set ranking.weights.freshness 2.0`).

- **Measured growth** (`observed_growth`) is computed strictly from two or more SQLite observations of the same repository across scans. When a repository has only been seen once, `stars_gained` is `null` and `observed_growth` is excluded from the score denominator so brand-new projects are not penalized.
- **Estimated popularity** (`stars_velocity_estimated` and `viral_potential_score`) is labeled `basis: public_metadata_estimate` and uses public star count divided by repository age plus freshness and recent push activity.

## v1.1.0 Configuration Sections (`config_version: 2`)

Existing v1.0.0 `config.yaml` files are upgraded automatically by deep-merging defaults while preserving every user-set key. See `config.example.yaml` for the full reference across all 17 top-level sections:

- **`discovery`**: Adds `mode` (`eco` 12h, `balanced` 6h, `active` 3h, `turbo` 1h, `custom`), `windows` (`6h`, `12h`, `24h`, `48h`, `7d`, `30d`), `max_daily_deliveries`, and V2 strategies (including optional `ai_tools` when `ai-tools` category is enabled).
- **`ranking`**: Adds `viral_score` weights (defaults: velocity `0.35`, activity `0.15`, fork_growth `0.10`, freshness `0.15`, docs `0.10`, releases `0.10`, category `0.05`) and tier thresholds (`Extreme` 90, `High potential` 75, `Promising` 50, `Moderate` 25, `Low` 0).
- **`hidden_gems`**: Bounds (`min_stars`, `max_stars`, `max_age_days`, `min_recent_push_days`, `require_readme_or_release`).
- **`quality_filter`**: Exclusion toggles (empty, archived, disabled, abandoned, unwanted forks, tutorial-only, spam, misleading, undocumented, duplicate mirrors) plus `blocklist` and `allowlist` (merged with SQLite `blocklists`; blocklist always takes precedence over allowlist).
- **`watchlist`**: Separate scan interval, default opt-in `notify_releases: false`, and alert limits.
- **`screenshot`**: Adds `preset` (`default`, `dark`, `light`, `repository-header`, `readme-focused`), `zoom`, `reuse_browser`, and `max_captures_per_browser`.
- **`telegram`**: Adds `inline_buttons` toggles (Open Repository, Save to Favorites, Add to Watchlist, Block Repository, Pause Discovery, View Status).
- **`performance`**: `wifi_only`, `charging_only_screenshots`, `min_battery_percent`, `min_available_ram_mb`, and `low_ram_defer_screenshots`.
- **`github`**: Adds named `profiles` and `active_profile` (env vars `GITHUB_TOKEN_<PROFILE>`); RepoFlux never rotates tokens automatically.

---

## v1.2.0 Configuration (`config_version: 3`)

Existing `config_version: 1` or `2` files are migrated automatically on load/startup without losing user settings (`performance.wifi_only` carries over to `wifi_only_upload`, and `charging_only` carries over to `charging_only_capture`). See `config.example.yaml` for the full annotated schema.

Key new sections/keys:
- `screenshot`: `capture_mode` (`combined`|`full`|`vertical`|`readme`|`extended`), `auto_scroll`, `scroll_delay_ms` (`500`), `wait_for_images`, `overlap_pixels` (`120`), `smart_boundary_adjustment`, `hide_sticky_elements`, `max_single_png_height` (`16000`), `max_page_height` (`60000`), `max_stitch_pixels` (`65000000`), `max_screenshots` (`80`), `max_capture_duration_seconds` (`180`), `duplicate_similarity_threshold` (`0.995`), `extra_pages` (`[]`, off by default).
- `packaging`: `enabled` (`true`), `format` (`zip`), `compression_level` (`6`), `store_png_uncompressed` (`true`), `max_archive_mb` (`48`), `max_single_file_mb` (`48`), `split_oversized` (`true`), `oversized_single_file_strategy` (`lossless_then_fail`|`fail`|`skip_with_warning`).
- `telegram`: `delivery_mode` (`folder`|`screenshots`|`full`|`complete`|`preview`), `reply_archive_to_link` (`true`), `send_preview_media` (`false`), `max_upload_mb` (`48`), `media_group_size` (`10`).
- `storage`: `packages_dir` (optional override; default `<REPOFLUX_HOME>/packages`), `date_wise_folders` (`true`), `delete_package_after_delivery` (`false`).
- `performance`: `wifi_only_upload`, `charging_only_capture`, `min_free_ram_mb`, `browser_concurrency` (`1`).

Environment overrides: `REPOFLUX_CAPTURE_MODE`, `REPOFLUX_DELIVERY_MODE`, `REPOFLUX_PACKAGING_ENABLED`, `REPOFLUX_DATE_WISE_FOLDERS`, `REPOFLUX_WIFI_ONLY_UPLOAD`, `REPOFLUX_CHARGING_ONLY_CAPTURE`.

## v1.3.0 Configuration (`config_version: 4`)

Existing v1.0.0–v1.2.0 `config.yaml` files are migrated automatically without losing user settings or credentials.

New sections & keys:
- `discovery.keywords` (`[]`): Up to 20 optional custom search keywords appended into discovery queries.
- `scheduler`: `preferred_delivery_hours` (`[]`), `active_days` (`mon`–`sun`), `maintenance_windows` (`[]`).
- `web`: `enabled` (`true`), `host` (`127.0.0.1`), `port` (`8080`), `authentication_required` (`true`), `allow_remote_access` (`false`), `allowed_hosts` (`[]`), `session_timeout_minutes` (`60`), `theme` (`dark`), `live_updates` (`true`), `pwa_enabled` (`true`), `expose_docs` (`false`), `max_request_body_bytes` (`2097152`), `preview_cache_mb` (`128`).
- `monitoring`: `enabled` (`true`), `refresh_interval_seconds` (`15`), `battery_monitoring` (`true`), `memory_monitoring` (`true`), `storage_monitoring` (`true`).
- `analytics`: `enabled` (`true`), `default_date_range` (`7`), `export_enabled` (`true`).

Environment overrides: `REPOFLUX_WEB_ENABLED`, `REPOFLUX_WEB_HOST`, `REPOFLUX_WEB_PORT`, `REPOFLUX_WEB_ALLOW_REMOTE`, `REPOFLUX_WEB_SESSION_TIMEOUT`, `REPOFLUX_WEB_THEME`, `REPOFLUX_WEB_LIVE_UPDATES`, `REPOFLUX_WEB_PWA_ENABLED`, `REPOFLUX_MONITOR_INTERVAL`. See [WEB_DASHBOARD.md](WEB_DASHBOARD.md) and [WEB_SECURITY.md](WEB_SECURITY.md).
