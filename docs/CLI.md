# RepoFlux CLI Reference (v1.3.0)

Global flags (accepted before `<command>`):

```text
--home <DIR>   Override RepoFlux data directory (default: ~/.local/share/repoflux)
-q, --quiet    Suppress non-essential output (used in background mode)
--json         Machine-readable JSON output where supported
--plain        Disable Rich tables/formatting
--no-color     Disable ANSI colors
--no-banner    Skip the startup banner
-V, --version  Show RepoFlux version and exit
```

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Success |
| `1` | General / runtime error |
| `2` | Usage or configuration error |
| `3` | Authentication error (GitHub/Telegram) |
| `4` | Network or connectivity error |
| `5` | Browser / screenshot error |
| `6` | Update verification or apply error |
| `130` | Interrupted by user (`Ctrl+C`) |

## Core & Service Commands

- `repoflux setup` — Interactive guided setup wizard (hidden credential input).
- `repoflux start` / `stop` / `restart` — Manage the supervised background service.
- `repoflux status` — Show service, scheduler, queue, and quota summary.
- `repoflux scan` — Run a discovery/screenshot/delivery cycle (`--dry-run`, `--category`, `--limit`).
- `repoflux pause` / `resume` — Pause or resume scheduled scans.
- `repoflux logs [--lines N] [--follow]` — Inspect RepoFlux logs.
- `repoflux boot enable|disable|status` — Manage Termux:Boot / startup hooks.

## Discovery, Ranking & Watchlists

- `repoflux mode [eco|balanced|active|turbo|custom]` — View or switch scheduler mode (`12h`/`6h`/`3h`/`1h`/`custom`).
- `repoflux categories [list|enable|disable|add|remove]` — Manage discovery categories (16 enabled + optional `ai-tools`).
- `repoflux rank [--limit N] [--category SLUG] [--min-score N] [--json]` — Show top ranked repositories with ViralScore and tier.
- `repoflux trending [--window 6h|12h|24h|48h|7d|30d] [--limit N] [--json]` — Show fastest-growing repositories from recorded observations.
- `repoflux hidden-gems [--limit N] [--json]` — List identified hidden-gem candidates.
- `repoflux watchlist list|add|remove|scan|events` — Manage separate developer/organization/repository/topic/keyword watchlists (`--releases` enables opt-in release alerts).

## Curation, Search, Queue & Exports

- `repoflux favorites [list|add <target>|remove <target>]` — Save or manage favorite repositories (protected from automatic cleanup).
- `repoflux blocklist [list|add <type> <value>|remove <type> <value>]` — Manage blocklist/allowlist entries (`--kind block|allow`; blocklist takes precedence).
- `repoflux queue [list|retry [<id>]|resolve <id> --status delivered|retry|skip|clear-failed]` — Inspect the 11-state priority queue, retry failed tasks, manually resolve `delivery_uncertain` entries, or clear failed tasks.
- `repoflux search <query> [--owner X] [--category X] [--min-stars N] [--min-score N] [--status X] [--json]` — Search stored repositories.
- `repoflux history [--today|--week|--limit N] [--status X] [--json]` — Inspect discovery and delivery history.
- `repoflux export --format csv|json [--output FILE] [--category X] [--status X] [--min-score N]` — Export secret-redacted, CSV-formula-safe history (strictly separate from Telegram deliveries).

## Dashboard, Diagnostics & Testing

- `repoflux dashboard [--once] [--overview|--discovery|--telegram|--system|--ranking]` — Render the terminal dashboard (never auto-runs in background mode).
- `repoflux health` — Run FluxGuard health checks.
- `repoflux doctor [--fix] [--yes]` — Run deep diagnostics; `--fix` performs safe bounded repairs after explicit confirmation.
- `repoflux test-github [--profile NAME]` — Validate GitHub token and inspect rate limits.
- `repoflux test-telegram` — Validate Telegram bot connectivity.
- `repoflux test-screenshot <owner/repo|url> [--preset default|dark|light|repository-header|readme-focused] [--zoom F]` — Capture and verify a `1080 × 1920` PNG screenshot.

## Credentials, Storage, Backups & Updates

- `repoflux github status|test|token-update` — Inspect or update named GitHub token profiles (RepoFlux does **not** rotate tokens automatically).
- `repoflux storage [--json]` — Show disk usage across database, screenshots, logs, temp, and backups.
- `repoflux cleanup [--dry-run] [--delivered] [--logs] [--temp] [--yes]` — Clean up delivered screenshots/logs/temp (never removes pending screenshots, favorites, or duplicate history; requires confirmation unless `--dry-run`).
- `repoflux backup [--full|--database|list] [--include-credentials]` — Create verified backups. `--include-credentials` requires `cryptography` (`RFENC1` AES-256-GCM + Scrypt) and prompts for a passphrase (min 8 chars).
- `repoflux restore <archive> [--yes]` — Verify and restore a backup archive.
- `repoflux check-update` — Check `mrdineshpathro/RepoFlux` releases.
- `repoflux update [--check] [--channel stable|beta]` — Download, verify SHA-256 + detached signature, stage, and atomically apply a verified release (never auto-installs by default).
- `repoflux rollback [--yes]` — Roll back to the previous installed release.
- `repoflux update-history [--json]` — Show recorded update events from SQLite.

---

## v1.2.0 Commands & Flags

- `repoflux capture [--url URL] [--full|--vertical|--combined|--readme|--extended] [--theme dark|light] [--extra PAGE...] [--no-package] [--send] [--resend] [--json]` — Local-only by default; requires `--send` to deliver to Telegram, and skips already-delivered repositories unless `--resend` is passed. Omit `--url` to process queued screenshot tasks.
- `repoflux capture-mode [full|vertical|combined|readme|extended] [--json]` — View or update the default capture mode.
- `repoflux delivery-mode [folder|screenshots|full|complete|preview] [--json]` — View or update the default Telegram delivery mode.
- `repoflux screenshots [list|validate|retry] [target] [--limit N] [--json]` — Inspect captured folders/jobs, validate PNG sequences, or requeue failed screenshot tasks.
- `repoflux packages [list|verify|rebuild] [target] [--limit N] [--json]` — List recorded ZIP packages, verify CRC/SHA-256/anti-traversal integrity, or rebuild a ZIP from its repository folder.
- `repoflux queue resume [github_id] [--limit N] [--json]` — Resume partial Telegram V3 deliveries without duplicating already-sent messages or parts.
- `repoflux queue failed [--limit N] [--json]` — List failed and uncertain capture/delivery items.
- `repoflux doctor --browser [--quick] [--json]` — Inspect local/remote Chromium readiness, Pillow availability, and platform hints.
- `repoflux dashboard --capture | --packages | --telegram | --system [--once]` — Dedicated v1.2.0 FluxCapture V3 and FluxPack dashboard panels displaying real measured counters only.

## v1.3.0 Web Dashboard Commands

All `repoflux web` commands share the same runtime directory, SQLite database, and configuration as the CLI and never spawn a second automation worker or scheduler.

- `repoflux web start [--host 127.0.0.1] [--port 8080] [--foreground] [--json]` — Start the optional web dashboard server (requires `repoflux[web]` and `web.enabled: true`; refuses non-loopback hosts unless `web.allow_remote_access: true`, auth enabled, and an admin user exists).
- `repoflux web stop [--json]` — Stop the running web dashboard server.
- `repoflux web restart [--host ...] [--port ...] [--json]` — Restart the web dashboard server.
- `repoflux web status [--json]` — Show enabled/installed/running state, bind address, URL, and admin setup status.
- `repoflux web open` — Open the dashboard URL via `termux-open-url` (Termux) or the system default browser.
- `repoflux web logs [--lines 80]` — Print trailing secret-redacted lines from `logs/web.log`.
- `repoflux web password-reset [--username admin] [--password-stdin]` — Create or reset the administrator password and revoke all existing browser sessions.
- `repoflux web enable [--json]` — Set `web.enabled: true`.
- `repoflux web disable [--json]` — Set `web.enabled: false` and stop any running web server.
- `repoflux web doctor [--json]` — Check web dependencies, enabled state, bind security, admin account, process status, and bundled static assets.
