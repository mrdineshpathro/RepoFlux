# Security Policy

## Supported Versions

| Version | Supported |
| ------- | --------- |
| 1.0.x   | Yes       |

## Reporting a Vulnerability

Please **do not** disclose suspected security vulnerabilities in public GitHub issues or pull requests.

Instead, report them privately via GitHub Security Advisories on this repository:

- `https://github.com/mrdineshpathro/RepoFlux/security/advisories/new`

Include:

- A clear description of the vulnerability and potential impact.
- Minimal reproduction steps or proof of concept.
- Your RepoFlux version (`repoflux version`) and platform.
- Any suggested remediation, if known.

We aim to acknowledge reports within 72 hours and coordinate a fix before public disclosure.

## Security Design Summary

- **Read-only GitHub inspection:** Only public repository metadata is fetched. RepoFlux never clones, installs, or executes discovered repositories and does not request private repo or write scopes.
- **Private runtime storage:** `.env`, `config.yaml`, SQLite databases, backups, and logs live outside the Git checkout under `~/.local/share/repoflux/` with `0700`/`0600` permissions (where supported by the filesystem).
- **Secret redaction:** Configured tokens, `Authorization` headers, `ghp_`/`github_pat_` patterns, and Telegram bot URLs are scrubbed from log output and error messages.
- **Telegram remote control:** Disabled by default (`telegram.remote_commands: false`). When enabled, commands are strictly allowlisted (no shell execution) and verified in constant time against authorized chat IDs and user IDs.
- **Safe updates:** `updates.automatic_install` is `false` by default. Release assets are restricted to official HTTPS GitHub domains, verified against `SHA256SUMS`, and require a valid detached signature (`openssl`, `gpg`, or `minisign`) unless explicitly bypassed with `--allow-unsigned`.
- **Safe archives & paths:** Tar/ZIP extraction blocks path traversal (TarSlip/ZipSlip), symlinks/hardlinks, special device files, and oversized payloads. Repository URLs are strictly validated against `https://github.com/<owner>/<repo>`.
- **Encrypted credential backups (v1.1.0):** Ordinary backups and CSV/JSON exports omit `.env` credentials by default. When `--include-credentials` is explicitly requested, RepoFlux encrypts `.env` inside the archive (`config/.env.enc`, `format_version: 2`) using the `RFENC1` envelope (`AES-256-GCM` authenticated encryption with `Scrypt` key derivation, minimum 8-character passphrase) via the optional `cryptography>=42.0.0` extra — there is no plaintext fallback, and backups are never uploaded automatically.
- **Multi-profile GitHub tokens & export safety (v1.1.0):** Named GitHub token profiles (`GITHUB_TOKEN_<NAME>`) are supported strictly for convenience (e.g., personal vs. secondary account); RepoFlux never rotates tokens to bypass rate limits. Exported CSV files neutralize spreadsheet formula prefixes (`=`, `+`, `-`, `@`, tab, CR) and redact secrets including `GITHUB_TOKEN_*`.
- **Metadata & safety boundary:** RepoFlux never executes or installs discovered repository code, and ranking/ViralScore labels never claim a repository is safe or guaranteed to stay popular.
