# Telegram Integration Guide

RepoFlux uses the official **Telegram Bot API** (`https://api.telegram.org`) to deliver discovered repositories and optionally accept remote management commands.

Default bot username: **`@PostRepo_bot`** (configurable via `TELEGRAM_BOT_USERNAME`).

## Strict Delivery Format

Every repository notification contains **only**:

1. The genuine `1080 × 1920` GitHub screenshot PNG (sent as a **document** via `sendDocument` by default so Telegram preserves full native resolution without JPEG compression).
2. The original clickable GitHub repository URL (`https://github.com/<owner>/<repo>`) in the caption.

RepoFlux never appends promotional banners, generated descriptions, titles, or hashtags to repository deliveries.

## Step 1: Obtain Your Bot Token

1. Open [@BotFather](https://t.me/BotFather) on Telegram.
2. Create a bot with `/newbot` (or retrieve your existing token for `@PostRepo_bot` via `/mybots` → *API Token*).
3. Keep the token strictly private — never paste it into public repositories, screenshots, or issues.

## Step 2: Obtain Your Authorized Chat ID

1. Open Telegram and send `/start` to your bot (`@PostRepo_bot`).
2. Run `repoflux setup` — it can optionally call `getUpdates` directly using your token to detect your chat ID automatically, or you can paste it manually.
3. For a **private chat**, your chat ID is a positive integer matching your Telegram user ID.
4. For a **group or channel**, add the bot as a member/administrator with permission to send media/documents; the chat ID begins with `-` (for example `-1001234567890`).

## Step 3: Verify Delivery

```bash
repoflux test-telegram
# Optionally send a short confirmation message:
repoflux test-telegram --send
```

## Optional Remote Control Commands

Remote control is **disabled by default** (`telegram.remote_commands: false`).

To enable it:

```bash
repoflux config set telegram.remote_commands true
# For group/channel chats, you MUST also explicitly list authorized sender user IDs:
# Add TELEGRAM_AUTHORIZED_USER_IDS=123456789 to ~/.local/share/repoflux/config/.env
```

### Authorization Rules

- Both the incoming **chat ID** and **sender user ID** are checked in constant time.
- Messages from other bots are always ignored.
- In a `private` chat, if `authorized_user_ids` is empty, `from.id == chat.id` is enforced.
- In a `group`, `supergroup`, or `channel`, commands are **rejected unless** `authorized_user_ids` explicitly includes the sender.
- Unauthorized attempts are logged (without secrets) and ignored.
- Arbitrary shell commands and credential inspection are **not** supported.

### Supported Commands

| Command | Action |
| --- | --- |
| `/start` | Confirm remote control is active |
| `/help` | List all supported commands |
| `/status` | Display version, running/paused state, uptime, and scan schedule |
| `/scan` | Request an immediate repository discovery scan |
| `/pause` | Pause scheduled discovery |
| `/resume` | Resume scheduled discovery |
| `/stats` | Show discovery, screenshot, delivery, duplicate, and failure counts |
| `/latest` | Show the most recently delivered repository and message ID |
| `/categories` | List enabled discovery categories |
| `/interval [value]` | View or update scan interval (e.g. `6h`, `30m`, `21600`; min `300s`, max `7d`) |
| `/limit [1-50]` | View or update max repositories per scan |
| `/queue` | Display pending, failed, and uncertain queue counts |
| `/health` | Display service and database health summary |
| `/storage` | Display RepoFlux storage and free disk space |
| `/version` | Show installed version and update channel |
| `/checkupdate` | Check official GitHub Releases for a newer version |
| `/watchlist` | List watched targets (or `/watchlist scan`) |
| `/favorites` | List saved favorite repositories |
| `/blocklist` | List blocklist/allowlist entries |
| `/report` | Send an on-demand daily summary report |

### Optional Inline Action Buttons (v1.1.0)

Repository delivery messages continue to contain **only** the genuine `1080 × 1920` PNG screenshot and the original clickable GitHub repository URL. When `telegram.inline_buttons.enabled` is set to `true` in `config.yaml`, RepoFlux attaches configurable inline keyboard buttons (Open Repository, Save to Favorites, Add to Watchlist, Block Repository, Pause Discovery, View Status). Every callback query is verified against the authorized chat/user IDs and deduplicated via SQLite (`telegram_processed_callbacks`) alongside persistent update offsets.

---

## Smart Folder Delivery V3 (v1.2.0)

In default `folder` mode, each repository is delivered independently with **zero generated captions, hashtags, or metadata**:
1. **Message 1:** Canonical GitHub repository URL only (`https://github.com/<owner>/<repo>`).
2. **Message 2+:** Verified `<owner>_<repo>_<github_id>.zip` (or `_part_001.zip`, `_part_002.zip`, ... when split) uploaded as an uncompressed Telegram document, replying to Message 1 when `telegram.reply_archive_to_link` is enabled.
3. **Optional Message 3 (off by default):** 9:16 screenshot media group (2–10 items) when `telegram.send_preview_media: true`.

Available `telegram.delivery_mode` values: `folder` (default), `screenshots`, `full`, `complete`, `preview`.

Per-component Telegram message IDs are persisted in `delivery_components`. If an upload fails after Message 1 succeeds, retries send **only** the remaining unsent archive/media parts (replying to the original Message 1) and never duplicate confirmed messages. Ambiguous post-send failures are marked `delivery_uncertain` and held for manual review.

### New Authorized Commands in v1.2.0 (26 total)

| Command | Description |
| --- | --- |
| `/capturemode [mode]` | View or switch FluxCapture V3 mode (`full`, `vertical`, `combined`, `readme`, `extended`) |
| `/deliverymode [mode]` | View or switch Telegram V3 delivery mode (`folder`, `screenshots`, `full`, `complete`, `preview`) |
| `/screenshots` | View screenshot counts on disk and recent capture jobs |
| `/packages` | View recent verified repository ZIP packages |
| `/failed` | List failed or uncertain capture/delivery items |
| `/retry <github_id\|all>` | Requeue failed items for retry (uncertain items require local review) |
