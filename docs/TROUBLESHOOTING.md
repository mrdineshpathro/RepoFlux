# Troubleshooting

Start every investigation with:

```bash
repoflux doctor
repoflux logs --lines 100
```

## Common Issues

### 1. `No compatible Chromium browser found`

- **Termux (ARM64):**
  ```bash
  pkg install -y x11-repo
  pkg update
  pkg install -y chromium
  chromium --version
  ```
- **Kali / Debian:**
  ```bash
  sudo apt-get update && sudo apt-get install -y chromium
  ```
- **Termux `i686` or low-RAM devices:** Run headless Chromium on another machine you control (for example, `chromium --headless=new --remote-debugging-port=9222`) over a private network/SSH tunnel and set:
  ```bash
  repoflux config set screenshot.backend remote
  repoflux config set screenshot.remote_url '"http://127.0.0.1:9222"'
  ```

### 2. Chromium crashes or times out on Android

- Keep `screenshot.concurrency: 1`.
- Ensure `screenshot.no_sandbox: auto` (or `true` on Termux, where user namespaces are unavailable).
- Increase `screenshot.timeout_seconds` (e.g., `90`) on slower mobile connections.
- On Android 12+, the Phantom Process Killer may kill background Chromium processes. Keep Termux unrestricted in battery settings and check Android Developer Options for disabling child-process restrictions.

### 3. `GitHub authentication failed (HTTP 401)` or low rate limits

- Verify your token has not expired and re-run `repoflux setup` (or update `GITHUB_TOKEN` in `~/.local/share/repoflux/config/.env`).
- Fine-grained PATs only need **Public Repositories (read-only)** access (no write scopes).
- Unauthenticated access is capped at **60 core requests/hour** and **10 search requests/minute**.

### 4. `Telegram HTTP 400: chat not found` or `403: bot was blocked`

- Open Telegram and send `/start` to your bot (`@PostRepo_bot`) at least once before verifying.
- For groups or channels, add the bot as a member/administrator with permission to post messages and use the full negative chat ID (e.g., `-1001234567890`).
- Test with `repoflux test-telegram --send`.

### 5. `uncertain` deliveries in `repoflux queue`

When a connection drops mid-upload to Telegram (or the process dies while sending), RepoFlux cannot confirm whether Telegram posted the message. Rather than risking a duplicate post, it marks the delivery `uncertain`.

1. Check your Telegram chat to see whether the repository was posted.
2. Reconcile in RepoFlux:
   ```bash
   # If it WAS delivered:
   repoflux queue resolve <github_id> --status delivered

   # If it was NOT delivered:
   repoflux queue resolve <github_id> --status retry
   ```

### 6. `.env is readable by group/others` warning

```bash
chmod 700 ~/.local/share/repoflux ~/.local/share/repoflux/config
chmod 600 ~/.local/share/repoflux/config/.env ~/.local/share/repoflux/config/config.yaml
```

*(Note: Android shared storage under `/sdcard` uses FUSE and may ignore POSIX `chmod`; keep `REPOFLUX_HOME` inside Termux's private `$HOME`.)*

### 7. Service stops after device reboot or screen lock

- Confirm `~/.termux/boot/repoflux` exists (`repoflux enable-boot`) and is executable.
- Verify **Termux:Boot** was installed from the **same store/source** as Termux and opened at least once.
- Inspect `~/.local/share/repoflux/logs/boot.log` and `service.log`.
- Review Android battery optimization settings in [INSTALLATION.md](INSTALLATION.md).

### 8. `Refusing to install unverified release` during `repoflux update`

Signature verification is enabled by default (`updates.require_signature: true`). Configure the maintainer's trusted public key (see [UPDATING.md](UPDATING.md)), or pass `--allow-unsigned` only if you explicitly choose checksum-only verification.

### 9. `--include-credentials` requires `cryptography`

RepoFlux refuses to embed plaintext `.env` secrets inside backups. Install the optional security extra:

- **Termux:** `pkg install python-cryptography -y`
- **Linux / venv:** `pip install -e ".[security]"`

Passphrases must be at least 8 characters.

### 10. `delivery_uncertain` items or Phantom Process Killer on Android 12+

- `delivery_uncertain` means a network timeout or ambiguous response occurred after uploading to Telegram; RepoFlux never automatically resends it to avoid duplicates. Check Telegram manually, then run `repoflux queue resolve <github_id> --status delivered`, `--status retry`, or `--status skip`.
- On Android 12+, if Chromium is killed silently during screenshots, disable battery optimization for Termux, lower `screenshot.max_captures_per_browser` (or disable `screenshot.reuse_browser`), and disable *child process restrictions* in Android Developer Options.
- If `repoflux mode` or battery/RAM adaptation is not triggering in Termux, verify `Termux:API` is installed and `termux-battery-status` returns valid JSON.

---

## v1.2.0 Capture, Packaging & Delivery Troubleshooting

- **No Chromium found:** Run `repoflux doctor --browser`. On Termux install `pkg install x11-repo -y && pkg install chromium -y`; on Kali/Debian install `sudo apt install -y chromium`; or configure `screenshot.remote_url` explicitly.
- **Job marked `incomplete`:** The page exceeded `screenshot.max_page_height` (60000 px), `max_screenshots` (80), or `max_capture_duration_seconds` (180 s). RepoFlux never silently truncates pages; raise the limit intentionally or switch to `--readme`.
- **Single full-page PNG unavailable:** When a stitched PNG would exceed `max_stitch_pixels` (65,000,000) or available RAM, RepoFlux keeps ordered slices and logs the reason. Switch to `--vertical` on low-RAM Android devices.
- **Oversized single file error:** RepoFlux attempts lossless PNG optimization first and refuses to silently drop quality. Set `packaging.oversized_single_file_strategy: skip_with_warning` only if you explicitly want oversized files skipped, or lower viewport dimensions intentionally.
- **Corrupt/interrupted ZIP or capture:** Run `repoflux packages verify`, `repoflux packages rebuild <id>`, or `repoflux health --fix` (FluxGuard cleans orphaned `.zip.tmp.*` files and resets stale in-progress jobs while preserving valid checkpoints).
- **`delivery_uncertain`:** A post-send network interruption occurred after transmitting data to Telegram. Check the Telegram chat directly before running `repoflux queue resolve <github_id> --status delivered|retry|skip`.
