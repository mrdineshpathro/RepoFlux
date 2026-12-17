# Updating & Rollback

RepoFlux updates exclusively from official **GitHub Releases** of `https://github.com/mrdineshpathro/RepoFlux`. It never executes unverified `curl | bash` scripts.

## Safety Guarantees

- **Automatic installation is disabled by default** (`updates.automatic_install: false`).
- **HTTPS-only GitHub hosts:** Download URLs (including redirect targets) are restricted to official GitHub release domains.
- **SHA-256 verification:** Every release artifact is checked against `SHA256SUMS`.
- **Signature verification (fail-closed):** By default (`updates.require_signature: true`), RepoFlux verifies the detached signature on `SHA256SUMS` using a configured trusted public key (`openssl`, `gpg`, or `minisign`).
- **Automatic backup:** Before staging an update, RepoFlux backs up the SQLite database and configuration to `~/.local/share/repoflux/backups/`.
- **Atomic switching & rollback:** Releases are staged under `~/.local/share/repoflux/releases/v<version>/` and swapped atomically via the `current` and `previous` symlinks. If staging, migration, or the post-update health check fails, RepoFlux automatically restores the previous release and pre-update backup.
- **Interrupted update recovery:** `releases/update-state.json` records progress so crashes mid-update are detected and cleaned up or rolled back on the next startup.
- **Preserved user data:** `.env`, `config.yaml`, `categories.yaml`, `repoflux.db`, duplicate history, screenshots, pending delivery queue, logs, and `~/.termux/boot/repoflux` remain untouched outside the versioned release directory.

## Commands

```bash
repoflux version
repoflux check-update
repoflux update --check
repoflux update
repoflux update --channel stable
repoflux update --channel beta
repoflux rollback
repoflux rollback --restore-backup
```

## Configuring a Trusted Release Signing Key

Place the maintainer's published public key into `~/.local/share/repoflux/config/trusted-keys/release-signing.pub` (or set `updates.trusted_key_path` / pass `--trusted-key`):

```bash
mkdir -p ~/.local/share/repoflux/config/trusted-keys
chmod 700 ~/.local/share/repoflux/config/trusted-keys
cp /path/to/release-signing.pub ~/.local/share/repoflux/config/trusted-keys/release-signing.pub
chmod 600 ~/.local/share/repoflux/config/trusted-keys/release-signing.pub
```

Supported signature formats:

- OpenSSL Ed25519 / RSA / ECDSA (`SHA256SUMS.sig` + PEM public key)
- GPG (`SHA256SUMS.asc` + armored/binary public key, with optional `updates.expected_fingerprint`)
- Minisign (`SHA256SUMS.minisig` + `.pub` key)

> If a release does not yet carry a detached signature and you explicitly choose checksum-only verification (`SHA256SUMS` only), pass `--allow-unsigned`:
>
> ```bash
> repoflux update --allow-unsigned
> ```
>
> Do not enable `updates.automatic_install: true` without a pinned trusted signing key — automatic installation always rejects unsigned releases.

## For Maintainers: Signing Releases with OpenSSL Ed25519

Generate a signing keypair offline (never commit the private key):

```bash
openssl genpkey -algorithm ED25519 -out repoflux-release-private.pem
chmod 600 repoflux-release-private.pem
openssl pkey -in repoflux-release-private.pem -pubout -out release-signing.pub
```

Add repository secrets in GitHub Settings → Secrets and variables → Actions:

- `REPOFLUX_SIGNING_KEY`: contents of `repoflux-release-private.pem`
- `REPOFLUX_SIGNING_PUB`: contents of `release-signing.pub`

Then tag a release matching `VERSION` (e.g. `git tag -s v1.1.0 -m "RepoFlux v1.1.0" && git push origin v1.1.0`). `.github/workflows/release.yml` builds the wheel, sdist, `RepoFlux-v1.1.0.tar.gz`, and `RepoFlux-v1.1.0.zip`, generates and verifies `SHA256SUMS`, signs it into `SHA256SUMS.sig`, verifies the signature, and publishes the GitHub Release with `RELEASE_NOTES.md`.

### v1.1.0 Updater Additions

- Both `.tar.gz` and `.zip` release archives are supported (using safe traversal/symlink-blocking extraction after SHA-256 and detached signature verification).
- Every update check/apply/rollback is recorded in the SQLite `update_history` table (`repoflux update-history`).
- Release downloads use the configured active GitHub token profile (`github.active_profile`) when present.
- Defaults remain `updates.automatic_check: true` and `updates.automatic_install: false`.

---

## Upgrading from v1.1.0 to v1.2.0

- Run `repoflux update` (or `repoflux update --channel beta` for pre-releases). `updates.automatic_install` remains `false`.
- On first launch after upgrading, RepoFlux creates a verified online SQLite backup (`pre-migration-v2-to-v3-*.db`) and migrates to schema v3 and `config_version: 3`.
- All previously delivered repository IDs are preserved with `pipeline_stage = fully_delivered` so they are **never** re-sent. Existing flat `repositories/<owner>_<repo>_<id>/` folders remain readable alongside new date-wise folders, and existing credentials, pending deliveries, screenshots, and ZIP packages are preserved.

## Upgrading from v1.2.0 to v1.3.0

1. Update the RepoFlux package (or run `repoflux update` if a signed release is configured).
2. On first invocation, RepoFlux creates an automatic pre-migration SQLite backup (when `database.backup_before_migration: true`), applies migration 4 (`web_*` tables), and upgrades `config.yaml` from `config_version: 3` to `4` while keeping all existing repositories, duplicate history, settings, and `.env` credentials intact.
3. Optionally install `pip install 'repoflux[web]'` and run `repoflux web start` (or `repoflux web password-reset` to set the admin password from the terminal).
