# Installation Guide

RepoFlux is designed primarily for **Android Termux (ARM64 / `aarch64`)** and secondarily for **Kali Linux** (and Debian-based Linux distributions).

> **Verification status notice (v1.0.0):** Automated unit and mocked integration tests were executed on Linux x86_64 (Debian 12, Python 3.11) without a live Chromium binary. **Real Android Termux ARM64 device testing and live Kali Linux testing have not yet been performed in this build environment.** Complete the smoke-test checklist at the bottom of this page after installing on your device.

## Prerequisites

- Python **3.10 or newer**
- Git
- OpenSSL (for release signature verification; preinstalled on most Termux/Linux systems)
- At least **150 MiB** free disk space (**500 MiB+** recommended if installing Chromium)
- A compatible Chromium browser **or** a reachable remote Chromium CDP endpoint
- A GitHub Personal Access Token (recommended; public-repo read-only)
- A Telegram Bot Token and authorized Chat ID

## 1. Android Termux (ARM64)

No root access is required. Install **Termux** from **F-Droid** or official GitHub releases (the legacy Google Play build is outdated and unsupported).

```bash
pkg update
pkg install git python -y

git clone https://github.com/mrdineshpathro/RepoFlux.git
cd RepoFlux

bash scripts/install.sh

repoflux setup
repoflux start
```

### How `scripts/install.sh` handles Termux

- Verifies platform, architecture, free disk space, and internet connectivity.
- Avoids full-system `pkg upgrade` operations.
- Installs `python`, `git`, and `openssl` if missing, plus optional prebuilt `python-pillow` when available (pure-Python PNG validation is used otherwise).
- Checks for native Chromium in Termux's **`x11-repo`** (`pkg install x11-repo && pkg install chromium`).
  - *Note:* Desktop Playwright browser binaries require glibc and are **not** used by RepoFlux.
  - *Note:* Termux Chromium excludes `i686` architectures. On `i686` or very low-RAM devices, pass `--skip-browser` and configure `screenshot.remote_url`.
- Creates an isolated virtual environment at `~/.local/share/repoflux/venv`.
- Installs a version-switching CLI wrapper at `$PREFIX/bin/repoflux`.
- Initializes private runtime directories (`0700`) and templates for `config.yaml` and `.env` (`0600`).

### Optional `termux-services` supervision

If you prefer `runit`-based supervision instead of RepoFlux's built-in supervisor:

```bash
pkg install termux-services -y
# Restart Termux session, then create $PREFIX/var/service/repoflux/run:
mkdir -p "$PREFIX/var/service/repoflux"
cat > "$PREFIX/var/service/repoflux/run" <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
exec 2>&1
exec repoflux --quiet start --foreground
EOF
chmod +x "$PREFIX/var/service/repoflux/run"
sv-enable repoflux
```

## 2. Kali Linux / Debian

```bash
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip openssl chromium

git clone https://github.com/mrdineshpathro/RepoFlux.git
cd RepoFlux

bash scripts/install.sh

repoflux setup
repoflux start
```

On non-Termux Linux, the CLI wrapper is placed in `~/.local/bin/repoflux`. Ensure `~/.local/bin` is on your `PATH`:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

### Non-interactive installation flags

```bash
bash scripts/install.sh --non-interactive --skip-setup --skip-tests
# Or skip Chromium installation (for remote browser backends):
bash scripts/install.sh --skip-browser
```

## 3. Termux:Boot Automatic Startup (Android)

1. Install **Termux:Boot** from the **same source** as Termux (e.g., F-Droid — mismatched signing keys prevent communication).
2. Open the **Termux:Boot** app **once** from your Android launcher so Android registers its boot receiver, then close it.
3. Enable RepoFlux boot startup:

```bash
repoflux enable-boot
```

This creates an executable script at `~/.termux/boot/repoflux` (`0700`) that:

- Acquires `termux-wake-lock` (when `service.wake_lock: true` and available).
- Exports `PREFIX`, `PATH`, and `REPOFLUX_HOME`.
- Waits briefly for Android networking to settle.
- Checks for an existing running instance to prevent duplicates.
- Starts `repoflux start --quiet` and writes any startup logs to `~/.local/share/repoflux/logs/boot.log`.

To disable automatic boot startup:

```bash
repoflux disable-boot
```

### Android Battery Optimization & Background Limits

> **Important:** Android vendors apply aggressive background process killing, Doze mode, and Phantom Process Killer limits. **Uninterrupted 24/7 execution cannot be guaranteed under every Android version or manufacturer ROM.**

To maximize reliability:

1. **Disable battery optimization** for both **Termux** and **Termux:Boot** (*Settings → Apps → Termux → Battery → Unrestricted / Don't optimize*).
2. **Enable Auto-start / Background activity** on OEM ROMs (MIUI/HyperOS, ColorOS, OneUI, OriginOS, EMUI).
3. **Lock Termux in Recents** if your launcher supports it.
4. **Android 12+ Phantom Process Killer:** Android may terminate child processes (including Chromium) if the system-wide phantom process limit is exceeded. Keep `screenshot.concurrency: 1` and disable child-process monitoring in Developer Options (or via ADB on Android 12–13) if Chromium is terminated unexpectedly.
5. **Keep wake-lock enabled** (`service.wake_lock: true`) when continuous scheduling is desired, understanding it increases idle battery usage modestly.

## 4. Real Android Termux Smoke-Test Checklist

Run these checks manually on your target Android Termux ARM64 device before relying on 24/7 operation:

- [ ] `uname -m` prints `aarch64` and `python --version` is `>= 3.10`.
- [ ] `bash scripts/install.sh` completes cleanly without root and without running `pkg upgrade`.
- [ ] `which repoflux` resolves to `$PREFIX/bin/repoflux` and `repoflux version` displays `RepoFlux v1.0.0`.
- [ ] `ls -ld ~/.local/share/repoflux` shows `drwx------` and `ls -l ~/.local/share/repoflux/config/.env` shows `-rw-------`.
- [ ] `repoflux setup` prompts securely (tokens hidden), validates GitHub & Telegram, and prints no secrets.
- [ ] `repoflux doctor` shows `OK` for Platform, Runtime Directory, Credentials, SQLite Database, Disk Space, GitHub API, Telegram Bot, and Browser.
- [ ] `chromium --version` succeeds and `repoflux test-screenshot --url https://github.com/torvalds/linux` produces a valid `1080 × 1920` dark-theme PNG with the repo name visible.
- [ ] `repoflux scan --limit 1` discovers 1 repository, creates `repositories/<owner>_<repo>_<id>/{screenshot.png,github_link.txt}`, and delivers ONLY the screenshot PNG document + canonical URL to Telegram.
- [ ] Re-running `repoflux scan --limit 1` skips the previously delivered repository (check `repoflux stats`).
- [ ] Disconnect Wi-Fi/mobile data, run `repoflux scan`, confirm graceful offline handling and preserved queue; reconnect and confirm recovery.
- [ ] `repoflux start`, confirm `repoflux status` shows `running`, then `repoflux dashboard` renders cleanly.
- [ ] `repoflux enable-boot`, reboot the phone, wait ~60s, and verify `repoflux status` is `running` and `~/.local/share/repoflux/logs/boot.log` has no errors.
- [ ] `repoflux backup` creates a `.tar.gz` + `.sha256`, and `repoflux restore <archive>` restores cleanly.

### v1.1.0 Real-Device Termux Checklist & Android Limits

1. **Optional encrypted backup support:**
   - [ ] Install Termux's prebuilt cryptography package (`pkg install python-cryptography -y`) or `pip install -e ".[security]"`.
   - [ ] Run `repoflux backup --include-credentials` (verify `config/.env.enc` is stored, not plaintext `.env`) and restore into a scratch `--home`.
2. **Optional `Termux:API` adaptive scheduling:**
   - [ ] Install `Termux:API` (F-Droid) + `pkg install termux-api -y`.
   - [ ] Verify `termux-battery-status` and `termux-wifi-connectioninfo` succeed; test `repoflux mode eco` / `balanced` / `active` and `repoflux dashboard --once --system`.
   - [ ] Verify wake-lock is acquired once on `repoflux start` and released cleanly on `repoflux stop`.
3. **v1.0.0 → v1.1.0 in-place upgrade:**
   - [ ] Back up an existing v1.0.0 `~/.local/share/repoflux`, update RepoFlux, run `repoflux status`, confirm pre-migration backup exists in `backups/` and previously delivered repo IDs remain deduplicated.
4. **Screenshot V2 & Telegram V2:**
   - [ ] Run `repoflux test-screenshot mrdineshpathro/RepoFlux --preset default` and `--preset readme-focused`; inspect genuine `1080 × 1920` PNG output on device.
   - [ ] Run `repoflux doctor --fix --yes`, `repoflux watchlist scan --dry-run`, `repoflux export --format csv`, and verify Telegram inline button callbacks when `telegram.inline_buttons.enabled: true`.
5. **Known Android background limits:**
   - Disable battery optimization ("Unrestricted") for both **Termux** and **Termux:Boot** in Android settings, and exempt Termux from aggressive OEM task killers (MIUI/HyperOS, OneUI, ColorOS, FunTouchOS).
   - Android 12+ may enforce the *Phantom Process Killer* on forked headless Chromium processes; enable *Disable child process restrictions* in Developer Options if Chromium is terminated unexpectedly during screenshots.
   - Keep `screenshot.reuse_browser` bounded (`max_captures_per_browser`) on devices with ≤4 GB RAM.

---

## v1.2.0 Additions (Optional Pillow & `packages/` Directory)

- `scripts/install.sh` creates `<REPOFLUX_HOME>/packages/` with `0700` permissions alongside `repositories/`, `data/`, `config/`, `logs/`, `backups/`, and `tmp/`.
- **Optional Pillow acceleration:** FluxCapture V3 works without Pillow using a pure-Python stdlib 8-bit PNG codec, or faster with Pillow installed:
  - **Android Termux:** `pkg install python-pillow -y` (Chromium via `pkg install x11-repo -y && pkg install chromium -y`)
  - **Kali / Debian Linux:** `pip install "repoflux[image]"` (or `pip install "repoflux[all]"` for `security` + `image`)
- **Remote Chromium (optional):** Never assume desktop browser binaries run natively on Android. Use native Termux Chromium or explicitly configure `screenshot.remote_url` pointing to a Chromium CDP endpoint you control.
- Verify browser readiness with `repoflux doctor --browser`.

## v1.3.0 Additions (Optional Web Dashboard)

Install the optional web dashboard extra with `pip install 'repoflux[web]'` or `bash scripts/install.sh --with-web` (use `--skip-web` to bypass the prompt). Core CLI features continue to work without `repoflux[web]`. On Android Termux, `python-pydantic` / `python-pydantic-core` are not currently packaged in official `termux-packages`; see [WEB_DASHBOARD.md](WEB_DASHBOARD.md) for `pkg install rust` or optional TUR PyPI wheel options.
