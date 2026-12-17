# RepoFlux Web Dashboard Security Model (`v1.3.0`)

RepoFlux is designed to be safe by default on personal Android devices (Termux) and Kali Linux hosts.

## Default Network Exposure

- Default bind address is **`127.0.0.1:8080`** (loopback only).
- Non-loopback binding (for example `0.0.0.0` or a LAN IP via `--host` or `web.host`) is **refused** unless all three conditions hold:
  1. `web.allow_remote_access: true` is explicitly configured.
  2. `web.authentication_required: true` remains enabled.
  3. At least one administrator password has already been configured (via first-time loopback setup or `repoflux web password-reset`).
- RepoFlux never auto-configures public exposure, UPnP port forwarding, or third-party tunneling.
- If you enable LAN access, place RepoFlux behind a **TLS-terminating reverse proxy** (such as Caddy or Nginx with HTTPS) and set `web.allowed_hosts` to the exact hostname/IP you intend to use. Do not expose plain HTTP over untrusted Wi-Fi networks or the public internet.

## Authentication, Sessions & Lockout

- **No hardcoded default password.** First-time setup is mandatory (username `^[A-Za-z0-9._-]{3,32}$`, password 8–256 characters).
- **Password hashing:** Salted `scrypt` (`N=16384, r=8, p=1`, random 16-byte salt, constant-time `hmac.compare_digest` verification).
- **Sessions:** 32-byte CSPRNG opaque tokens stored in SQLite (`web_sessions`) strictly as **SHA-256 digests**. Delivered via the `rf_session` cookie (`HttpOnly`, `SameSite=Lax`, and `Secure` when served over HTTPS). Default expiration is 60 minutes (`web.session_timeout_minutes`).
- **Brute-force protection:** Account lockout begins after 5 consecutive failed logins with exponential backoff (`min(1800, 30 * 2^n)` seconds), alongside a per-IP rate cap of 20 attempts per 15 minutes (`web_login_attempts`).
- **Password reset / change:** Changing or resetting the password immediately revokes all existing sessions in `web_sessions`. `repoflux web password-reset` accepts input via interactive hidden prompt or `--password-stdin` — never as a CLI argument that would appear in process listings.

## Request & Header Protections

- **Host header validation:** `SecurityMiddleware` rejects unexpected `Host` headers (`400`) to mitigate DNS rebinding and host-header injection.
- **Origin validation:** State-changing requests carrying an `Origin` header must match the request scheme (`http`/`https`) and `Host` (`403` on mismatch or `Origin: null`).
- **CSRF protection:** Every authenticated mutating endpoint verifies the `X-CSRF-Token` header against the session's bound CSRF token in constant time.
- **Body size cap:** Requests exceeding `web.max_request_body_bytes` (default 2 MiB) return `413 Payload Too Large` (checked via both `Content-Length` and chunked body length).
- **Security headers:**
  - `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'`
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Referrer-Policy: same-origin`
  - `Permissions-Policy: camera=(), microphone=(), geolocation=(), payment=()`
  - `Cache-Control: no-store, max-age=0` on all `/api/` endpoints and authenticated HTML pages.
- **XSS prevention:** All dynamic text in frontend templates/JS is strictly HTML-escaped (no unescaped `innerHTML`), and external links pass `safeUrl()` allowing only `http:`/`https:` with `rel="noopener noreferrer"`.

## Secrets, Filesystem & Real-Time Streams

- **Secret isolation:** Stored `GITHUB_TOKEN`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID` are **never** returned in `GET /api/v1/settings` or `GET /api/v1/telegram/status` (only configured flags and fixed masked placeholders — no secret characters are returned). Log streams, log downloads, `FluxEvents` payloads, and `repoflux web logs` run through `repoflux.security.redact_text` / `redact_mapping`.
- **Containment & anti-traversal:** Screenshot, folder-file, package, and backup routes resolve paths exclusively within their respective configured runtime directories using `is_safe_contained_file`, rejecting `..`, absolute paths, null bytes, and symlinks pointing outside the allowed root. Unrestricted filesystem browsing is never exposed.
- **No arbitrary shell or remote scripts:** Every action invokes typed internal Python services directly. Update installs verify SHA-256 checksums and (by default) detached cryptographic signatures before applying.
- **Authenticated bounded streams:** Both `/api/v1/events/stream` and `/api/v1/logs/stream` require a valid session cookie and use bounded per-client queues to prevent memory exhaustion on low-RAM Android devices.
- **Audit logging:** Authentication, settings changes, credential updates, delivery/capture triggers, blocklist updates, backups/restores, and updates are recorded in `web_audit_log`.
