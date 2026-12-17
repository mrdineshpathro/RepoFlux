# FluxCapture V3 — Full Repository Capture, FluxSlice & FluxQuality

RepoFlux v1.2.0 replaces single-viewport snapshots with **FluxCapture V3** (`repoflux/capture/`), which renders genuine public GitHub repository pages using an isolated headless Chromium session via the Chrome DevTools Protocol (CDP), scrolls to trigger lazy-loaded assets, captures the full landing page, splits it into crisp 9:16 vertical segments, and validates every frame before packaging or delivery.

> **Authenticity guarantee:** RepoFlux never places watermarks, developer branding, badges, or fabricated webpage elements onto captured screenshots, and never bypasses authentication, CAPTCHA, or access restrictions.

## Capture Modes

Configure `screenshot.capture_mode` (or run `repoflux capture-mode <mode>` / `repoflux capture --url <URL> --<mode>`):

| Mode | Full Page (`full_repository.png`) | 9:16 Vertical Slices (`screenshots/screenshot_NNN.png`) | Extra Public Pages (`pages/*.png`) |
| --- | :---: | :---: | :---: |
| `combined` *(default)* | Yes | Yes | No |
| `full` | Yes | No | No |
| `vertical` | No | Yes | No |
| `readme` | README section clip | Yes | No |
| `extended` | Yes | Yes | Opt-in (`releases`, `contributors`, `license`, `wiki`, `docs`) |

Extra public pages are **off by default** (`screenshot.extra_pages: []`). Authenticated or private GitHub routes (such as `/settings`, `/login`, `/actions`, `/security/advisories`) are blocked.

## Pipeline Steps

1. **Isolated browser session (`browser.py`):** Launches headless Chromium with an isolated `Target.createBrowserContext`, dark or light `color_mode` cookie + `prefers-color-scheme` emulation, and strict redirect/SSRF checking (`validate_redirect_target` blocks private/local networks and non-GitHub hosts by default). Optional remote Chromium is used **only** when `screenshot.remote_url` is explicitly configured.
2. **Intelligent auto-scroll (`auto_scroll.py`):** Gradually scrolls from top to bottom (`scroll_delay_ms: 500`), converts lazy `<img>` elements to eager loading, waits for image completion and layout stabilization, guards against endless-scroll pages via `max_page_height` (default `60000` px) and `max_capture_duration_seconds` (default `180` s), and returns to `y=0`. If a safety limit is hit before the true bottom, the job is explicitly marked `incomplete` rather than silently truncated.
3. **Full-page capture & stitching (`full_page.py`, `stitch.py`):**
   - Attempts native CDP `Page.captureScreenshot(captureBeyondViewport=True)` when height is within `max_single_png_height` (`16000` px) and `max_stitch_pixels` (`65000000`).
   - Otherwise falls back to ordered viewport-sized tiles saved to disk with per-tile SHA-256 checkpoints, hiding sticky/fixed chrome after the top slice (`hide_sticky_elements: true`) to prevent repeated headers.
   - If a stitched single PNG still exceeds `max_stitch_pixels` or available memory, RepoFlux retains the ordered tiles, records the exact unavailability reason, and stream-slices them directly without crashing.
4. **Resumable checkpoints (`capture_resume.py`):** Checkpoints are stored in SQLite `capture_checkpoints` (and mirrored under `tmp/capture_checkpoints/`). On resume after a crash or Android kill, RepoFlux verifies the URL, SHA-256 of each saved tile, dimensions, theme, mode, and `content_fingerprint` — if the page content or layout changed, it discards stale tiles and recaptures cleanly.
5. **FluxSlice (`vertical_split.py`):** Splits `full_repository.png` (or ordered tiles) into sequential `1080×1920` (9:16) PNGs (`screenshot_001.png`, `screenshot_002.png`, ...) with configurable overlap (`overlap_pixels: 120`, default) and optional low-variance smart boundary adjustment (`smart_boundary_adjustment: true`). Images are **never stretched**; a shorter final slice receives neutral theme-matched bottom padding.
6. **FluxQuality (`image_validator.py`):** Validates every image for PNG chunk integrity, exact/bounded dimensions, minimum byte size, blank/black/white detection, SHA-256, 64-bit dHash perceptual similarity (`duplicate_similarity_threshold: 0.995` rejects near-identical consecutive frames; `soft_similarity_warning: 0.95` warns without falsely rejecting legitimately similar code sections), sequence completeness, and DOM error states (HTTP 404/429/401/403/5xx, CAPTCHA, login walls, browser errors). Invalid screenshots are never delivered.

## PNG Backend (Pillow + Pure-Python Fallback)

`repoflux/capture/_png.py` automatically uses Pillow when installed (`pkg install python-pillow` on Termux or `pip install 'repoflux[image]'` on Linux) for fast native performance. If Pillow is absent, it falls back to a built-in pure-Python stdlib 8-bit PNG codec (with zlib decompression-bomb guard via `zlib.decompressobj`).

## Browser Diagnostics

```bash
repoflux doctor --browser
repoflux doctor --browser --quick --json
```

## Manual Capture (Local-Only by Default)

```bash
# Capture and package locally (does NOT send to Telegram)
repoflux capture --url https://github.com/owner/repo --combined

# Vertical-only, skip ZIP creation
repoflux capture --url https://github.com/owner/repo --vertical --no-package

# Explicitly deliver to Telegram (honors duplicate prevention)
repoflux capture --url https://github.com/owner/repo --send

# Explicitly resend a previously delivered repository
repoflux capture --url https://github.com/owner/repo --send --resend
```
