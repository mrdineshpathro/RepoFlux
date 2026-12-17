# RepoFlux Web Dashboard (`v1.3.0`)

The **RepoFlux Web Dashboard** is an optional, lightweight, locally served control center for managing RepoFlux on Android Termux (ARM64) and Kali/Debian Linux without requiring Node.js at runtime, Docker, or root privileges.

It shares the **exact same** SQLite database, `config.yaml`, `.env`, discovery engine, capture pipeline, ZIP packaging, Telegram delivery queue, backup/restore manager, and updater as the `repoflux` CLI. Starting the web server never spawns a second automation service or duplicate scheduler.

---

## Installation

Core RepoFlux CLI dependencies (`requests`, `PyYAML`, `rich`, `tzdata`) remain minimal. Install the optional `web` extra when you want the browser dashboard:

### Kali / Debian Linux (and standard desktop Python)

```bash
pip install 'repoflux[web]'
# Or from a cloned repository:
pip install -e '.[web]'
# Or via the installer:
bash scripts/install.sh --with-web
```

Optional preview thumbnails use Pillow (`pip install 'repoflux[image]'` or `pkg install python-pillow`). Without Pillow, the gallery serves the original PNG directly and never alters stored originals.

### Android Termux (ARM64)

> **Honest compatibility note:** Live inspection of `termux/termux-packages` and `termux-user-repository/tur` confirms that `python-pydantic` and `python-pydantic-core` do **not** currently have official Termux APT packages (unlike `python-pillow` and `python-cryptography`, which are available via `pkg`). RepoFlux deliberately depends on pure-Python `uvicorn` (not `uvicorn[standard]`), avoiding `uvloop`/`httptools`, and keeps `web` as an optional extra so core CLI installation always succeeds quickly.

If no prebuilt `pydantic-core` wheel is available for your Termux Python/ABI, choose one of:

1. Build `pydantic-core` with the Termux Rust toolchain:
   ```bash
   pkg install rust
   pip install 'repoflux[web]'
   ```
2. Or install from a Termux-compatible third-party wheel index if you trust it (for example, the Termux User Repository PyPI index `https://termux-user-repository.github.io/pypi/`):
   ```bash
   pip install --extra-index-url https://termux-user-repository.github.io/pypi/ 'repoflux[web]'
   ```

*(Real Android Termux ARM64 installation has not been executed in the automated CI sandbox; desktop Linux tests are verified instead.)*

---

## Quick Start

```bash
# 1. Start the web server (default bind: http://127.0.0.1:8080)
repoflux web start

# 2. Check status or open in your default browser
repoflux web status
repoflux web open

# 3. Stop / restart / inspect redacted logs / run readiness checks
repoflux web stop
repoflux web restart
repoflux web logs --lines 100
repoflux web doctor
```

On the **first visit** to `http://127.0.0.1:8080`, RepoFlux redirects to `/login` and prompts you to create a local administrator username and password (minimum 8 characters). There is **no hardcoded default password**.

To create or reset the administrator password from the terminal (which also revokes all existing browser sessions):

```bash
repoflux web password-reset --username admin
# Or non-interactively via stdin (never passed on the command line):
printf '%s\n' 'YourStrongPasswordHere' | repoflux web password-reset --username admin --password-stdin
```

To disable the web dashboard (preventing `repoflux web start` and stopping any running server):

```bash
repoflux web disable
repoflux web enable
```

---

## Sections & Capabilities

The responsive interface defaults to the RepoFlux dark theme (`#070b14` / `#0f172a` with cyan, purple, and emerald accents), offers a light-theme toggle, uses a sidebar on desktop and a bottom navigation bar on mobile, and bundles all HTML/CSS/JS/SVG chart assets locally with **zero external CDN requests**.

| Section | Path | Purpose |
| --- | --- | --- |
| Overview | `/` | Live KPIs, service/scan status, GitHub quota refresh, quick scan trigger, and 7 real-data charts |
| Live Discovery | `/discover` | Start/dry-run scan, pause/resume discovery, edit mode/filters/languages/custom keywords, toggle categories, view rejections |
| Repository Library | `/repositories` | Table and card views, search/filters/sorting/pagination, copy URL, favorite, recapture, deliver (with explicit resend confirmation for duplicates/uncertain), block |
| Trending | `/trending` | Top predicted `ViralScore` separated from fastest **measured** star growth (requires ≥2 observations) |
| Hidden Gems | `/hidden-gems` | Filtered repository view for flagged hidden gems |
| Watchlists | `/watchlists` | Add/remove developers, organizations, repositories, topics, and keywords (release alerts opt-in) |
| Favorites | `/favorites` | Saved favorite repositories |
| Screenshot Gallery | `/screenshots` | Lazy-loaded local JPEG preview thumbnails (originals untouched), 9:16 vertical tab, scrollable full-page tab, extra pages, lightbox with zoom, swipe, keyboard navigation, and downloads |
| Capture Manager | `/capture` | Manual capture for public GitHub URLs (**local-only by default**; opt-in Telegram queuing), 5 modes (`combined`, `full`, `vertical`, `readme`, `extended`), settings, recent capture jobs |
| Folders & Packages | `/packages` | Browse contained repository folders, inspect per-file SHA-256 checksums, download/verify/rebuild ZIP archives |
| Telegram | `/telegram` | `@PostRepo_bot` status with masked token/chat ID, test connection, pause/resume delivery, retry failed components, configure delivery mode & credentials (stored tokens are never returned) |
| Delivery Queue | `/queue` | Pipeline stage counters, active/recent tasks, priority updates, cancel, pause/resume, manual reconciliation for `delivery_uncertain` (never auto-retried) |
| Analytics | `/analytics` | 15 charts computed strictly from SQLite records across 5 date ranges (Today, 7d, 30d, 90d, Custom), plus CSV and JSON export |
| Scheduler | `/scheduler` | `eco` / `balanced` / `active` / `turbo` / `custom`, timezone (`Asia/Kolkata` default), preferred delivery hours, active days, Wi-Fi/charging/battery-aware toggles |
| System Monitor | `/system` | OS/arch, CPU, RAM, RepoFlux & browser RSS, disk free, optional battery (`Termux:API`), SQLite integrity/size, browser status, doctor checks (missing metrics report `Unavailable`) |
| Live Logs | `/logs` | Authenticated SSE log stream, severity/module/search filters, pause/resume, redacted log download |
| Settings | `/settings` | Web/appearance controls, credential updates, password change, and validated atomic JSON editing across all configuration sections with restart-required indicators |
| Backups | `/backups` | Create DB-only/full/screenshot backups, opt-in encrypted `.env` backups (passphrase ≥ 8 chars), verify, download (plaintext credential archives blocked), restore with confirmation and safety backup |
| Updates | `/updates` | Check GitHub Releases, verify/install with confirmation (blocked during active scan/capture; auto-install stays off), rollback, history |
| Documentation | `/docs` | Offline allowlisted Markdown viewer for RepoFlux docs |
| About | `/about` | RepoFlux version, edition, developer, license, and official links |

---

## Offline Use & Optional PWA

- All stored repository data, screenshots, packages, logs, analytics, settings, and bundled documentation work **offline**. Internet access is only used for GitHub discovery/rendering, Telegram delivery, and update checks.
- A web app manifest (`/manifest.json`), icons (`/static/icons/`), and minimal service worker (`/service-worker.js`) are served when `web.pwa_enabled: true`.
- The service worker caches **only** public static UI shell assets and `/offline`. It **never** caches `/api/` responses, `/login`, credentials, or private repository data, and clears its caches when you click **Logout**.
- Browsers only register service workers and offer PWA install prompts in **secure contexts** (`https://` or `http://localhost` / `http://127.0.0.1`). Plain HTTP over a LAN IP address will not enable PWA installation.
