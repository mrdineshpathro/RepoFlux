"""Security primitives: validation, secret redaction, safe archive IO, and signatures."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import tarfile
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REDACTED = "[REDACTED]"

_GITHUB_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,37}[A-Za-z0-9])?$")
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SHA256_HEX_RE = re.compile(r"^[a-fA-F0-9]{64}$")

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(https?://api\.telegram\.org/bot)[^/\s]+", re.IGNORECASE),
    re.compile(r"\bbot\d{6,}:[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b\d{7,12}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|token)\s+)[^\s,'\";}]+"),
    re.compile(r"(?i)(\b(?:GITHUB_TOKEN(?:_[A-Z0-9_]+)?|TELEGRAM_BOT_TOKEN)\s*=\s*)[^\s'\"#]+"),
    re.compile(r"(?i)(\b(?:set-cookie|cookie|x-csrf-token)\s*[:=]\s*)[^\r\n]+"),
    re.compile(r"(?i)(\b(?:rf_session|csrf_token)\s*=\s*)[^\s;,\"'}]+"),
    re.compile(
        r"(?i)([\"']?(?:password|passphrase|password_hash|session_token)[\"']?\s*[:=]\s*[\"'])[^\"']+"
    ),
)

ALLOWED_GITHUB_RELEASE_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)


class SecurityError(ValueError):
    """Raised when a security validation or integrity check fails."""


class SecretRedactor:
    """Thread-safe secret scrubber for logs, URLs, and error strings."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: set[str] = set()

    def register(self, secret: str | None) -> None:
        if not secret:
            return
        cleaned = str(secret).strip()
        if len(cleaned) < 6:
            return
        with self._lock:
            self._secrets.add(cleaned)

    def clear(self) -> None:
        with self._lock:
            self._secrets.clear()

    def redact(self, text: str) -> str:
        if not text:
            return text
        result = str(text)
        with self._lock:
            # Replace longest secrets first to avoid partial remnants.
            secrets = sorted(self._secrets, key=len, reverse=True)
        for secret in secrets:
            if secret in result:
                result = result.replace(secret, REDACTED)
        for pattern in _SECRET_PATTERNS:
            if pattern.groups >= 1:
                result = pattern.sub(rf"\1{REDACTED}", result)
            else:
                result = pattern.sub(REDACTED, result)
        return result


GLOBAL_REDACTOR = SecretRedactor()


class RedactingLogFilter(logging.Filter):
    """Logging filter that redacts secrets from message and formatted arguments."""

    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor or GLOBAL_REDACTOR

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = self._redactor.redact(rendered)
        record.args = ()
        if record.exc_text:
            record.exc_text = self._redactor.redact(record.exc_text)
        return True


def redact_text(text: str) -> str:
    """Redact secrets using the process-wide redactor."""
    return GLOBAL_REDACTOR.redact(text)


def constant_time_equals(left: str | int | None, right: str | int | None) -> bool:
    """Compare two values in constant time."""
    if left is None or right is None:
        return False
    return hmac.compare_digest(
        str(left).strip().encode("utf-8"), str(right).strip().encode("utf-8")
    )


def validate_github_repo_slug(slug: str) -> tuple[str, str]:
    """Validate and split a ``owner/repo`` GitHub slug."""
    if not isinstance(slug, str) or "/" not in slug:
        raise SecurityError(f"Invalid GitHub repository slug: {slug!r}")
    parts = slug.strip().split("/")
    if len(parts) != 2:
        raise SecurityError(f"Invalid GitHub repository slug: {slug!r}")
    owner, repo = parts
    if not _GITHUB_OWNER_RE.match(owner):
        raise SecurityError(f"Invalid GitHub owner name: {owner!r}")
    if not _GITHUB_REPO_RE.match(repo) or repo in {".", ".."}:
        raise SecurityError(f"Invalid GitHub repository name: {repo!r}")
    return owner, repo


def validate_github_repo_url(url: str) -> str:
    """Validate a public GitHub repository URL and return its canonical HTTPS form."""
    if not isinstance(url, str):
        raise SecurityError("Repository URL must be a string.")
    raw = url.strip()
    if any(ch in raw for ch in ("\r", "\n", "\x00", "\t", " ")):
        raise SecurityError("Repository URL contains illegal whitespace or control characters.")
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        raise SecurityError(f"Only HTTPS GitHub URLs are permitted, got scheme {parsed.scheme!r}.")
    if parsed.username or parsed.password:
        raise SecurityError("Repository URL must not embed credentials.")
    if parsed.port is not None:
        raise SecurityError("Repository URL must not specify a custom port.")
    if (parsed.hostname or "").lower() != "github.com":
        raise SecurityError(f"Repository URL host must be github.com, got {parsed.hostname!r}.")
    if parsed.query or parsed.fragment or parsed.params:
        raise SecurityError("Repository URL must not contain query parameters or fragments.")
    path_parts = [p for p in parsed.path.split("/") if p]
    if len(path_parts) != 2:
        raise SecurityError(f"Repository URL must point to /owner/repo, got {parsed.path!r}.")
    owner, repo = path_parts
    if repo.endswith(".git") and len(repo) > 4:
        repo = repo[:-4]
    owner, repo = validate_github_repo_slug(f"{owner}/{repo}")
    return f"https://github.com/{owner}/{repo}"


_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_BLOCKED_GITHUB_SUBPATH_PREFIXES = frozenset(
    {"login", "session", "signup", "join", "settings", "password_reset", "auth", "oauth"}
)
_ALLOWED_GITHUB_EXTRA_ROOTS = frozenset(
    {"releases", "graphs", "blob", "tree", "wiki", "tags", "security", "issues", "discussions"}
)


def is_private_or_local_host(host: str, *, resolve_dns: bool = False) -> bool:
    """Return True if *host* refers to a loopback, private, link-local, or local network address."""
    cleaned = str(host or "").strip().lower().rstrip(".")
    if not cleaned:
        return True
    if cleaned in {"localhost", "ip6-localhost", "ip6-loopback", "0.0.0.0"}:  # noqa: S104  # nosec B104
        return True
    if cleaned.endswith(_LOCAL_HOST_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(cleaned.strip("[]"))
        return bool(
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        pass
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(cleaned, None, proto=socket.IPPROTO_TCP)
            for _fam, _type, _proto, _canon, sockaddr in infos:
                addr = str(sockaddr[0]).split("%", 1)[0]
                if is_private_or_local_host(addr, resolve_dns=False):
                    return True
        except OSError:
            return False
    return False


def validate_github_public_page_url(url: str) -> str:
    """Validate an HTTPS public GitHub repository page or safe read-only subpath URL."""
    if not isinstance(url, str):
        raise SecurityError("GitHub page URL must be a string.")
    raw = url.strip()
    if any(ch in raw for ch in ("\r", "\n", "\x00", "\t", " ")):
        raise SecurityError("URL contains illegal whitespace or control characters.")
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        raise SecurityError(f"Only HTTPS GitHub URLs are permitted, got {parsed.scheme!r}.")
    if parsed.username or parsed.password or parsed.port is not None:
        raise SecurityError("GitHub URL must not embed credentials or a custom port.")
    if (parsed.hostname or "").lower() != "github.com":
        raise SecurityError(f"URL host must be github.com, got {parsed.hostname!r}.")
    if parsed.query or parsed.fragment or parsed.params:
        raise SecurityError("GitHub page URL must not contain query parameters or fragments.")
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise SecurityError(f"URL must point to /owner/repo[/...], got {parsed.path!r}.")
    if any(p in {".", ".."} for p in parts):
        raise SecurityError("URL path contains traversal segments.")
    owner, repo = validate_github_repo_slug(f"{parts[0]}/{parts[1]}")
    if len(parts) == 2:
        return f"https://github.com/{owner}/{repo}"
    if parts[2].lower() in _BLOCKED_GITHUB_SUBPATH_PREFIXES:
        raise SecurityError(f"Disallowed GitHub subpath: /{parts[2]}")
    if parts[2].lower() not in _ALLOWED_GITHUB_EXTRA_ROOTS:
        raise SecurityError(f"Unsupported public GitHub subpath: /{parts[2]}")
    return "https://github.com/" + "/".join([owner, repo, *parts[2:]])


def validate_capture_url(url: str, *, allow_local_test_urls: bool = False) -> tuple[str, str, str]:
    """Validate a URL for FluxCapture V3 and return ``(canonical_url, owner, repo_name)``.

    Permits only canonical public ``https://github.com/<owner>/<repo>`` URLs unless
    *allow_local_test_urls* is explicitly enabled for controlled local integration tests.
    """
    raw = str(url or "").strip()
    if allow_local_test_urls:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() in {"http", "https"} and host in {"127.0.0.1", "localhost", "::1"}:
            if parsed.username or parsed.password:
                raise SecurityError("Test capture URL must not embed credentials.")
            parts = [p for p in parsed.path.split("/") if p]
            owner = sanitize_filename(parts[0] if len(parts) >= 2 else "local", max_len=40)
            repo = sanitize_filename(parts[1] if len(parts) >= 2 else "repo", max_len=80)
            return raw, owner, repo
    canonical = validate_github_repo_url(raw)
    parts = [p for p in urlparse(canonical).path.split("/") if p]
    return canonical, parts[0], parts[1]


def validate_redirect_target(
    url: str,
    *,
    allowed_hosts: frozenset[str] = frozenset({"github.com"}),
    allow_local: bool = False,
    resolve_dns: bool = False,
) -> str:
    """Ensure a browser redirect target stays on allowed public HTTPS hosts (blocks SSRF)."""
    raw = str(url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        raise SecurityError("Empty or malformed redirect target.")
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if parsed.username or parsed.password:
        raise SecurityError("Redirect target must not embed credentials.")
    if allow_local and scheme in {"http", "https"} and host in {"127.0.0.1", "localhost", "::1"}:
        return raw
    if scheme != "https":
        raise SecurityError(f"Blocked non-HTTPS redirect target: {raw}")
    if is_private_or_local_host(host, resolve_dns=resolve_dns):
        raise SecurityError(f"Blocked redirect to private/local address: {host}")
    if host not in allowed_hosts:
        raise SecurityError(f"Blocked redirect to untrusted host: {host}")
    if parsed.path.lower().startswith(("/login", "/session", "/signup", "/join")):
        raise SecurityError(f"Blocked redirect to authentication page: {parsed.path}")
    return raw


def validate_github_release_asset_url(url: str) -> str:
    """Ensure a release download URL uses HTTPS on an official GitHub domain."""
    if not isinstance(url, str) or not url.strip():
        raise SecurityError("Release asset URL is empty.")
    raw = url.strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        raise SecurityError(f"Release asset URL must use HTTPS: {raw}")
    if parsed.username or parsed.password:
        raise SecurityError("Release asset URL must not embed credentials.")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_GITHUB_RELEASE_HOSTS:
        raise SecurityError(f"Untrusted release asset host: {host!r}")
    return raw


def validate_remote_browser_url(url: str) -> str:
    """Validate an optional remote Chromium CDP endpoint URL."""
    if not isinstance(url, str) or not url.strip():
        raise SecurityError("Remote browser URL is empty.")
    raw = url.strip()
    if any(ch in raw for ch in ("\r", "\n", "\x00", " ")):
        raise SecurityError("Remote browser URL contains illegal characters.")
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https", "ws", "wss"}:
        raise SecurityError(f"Unsupported remote browser scheme: {parsed.scheme!r}")
    if not parsed.hostname:
        raise SecurityError("Remote browser URL is missing a hostname.")
    if parsed.username or parsed.password:
        raise SecurityError("Remote browser URL must not embed credentials.")
    return raw


def sanitize_filename(value: str, max_len: int = 80, fallback: str = "item") -> str:
    """Sanitize a string into a safe single path component."""
    cleaned = _SAFE_FILENAME_RE.sub("_", str(value or "").strip())
    cleaned = cleaned.strip("._-")
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    if not cleaned or cleaned in {".", ".."}:
        cleaned = fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("._-") or fallback
    return cleaned


def safe_join(base_dir: Path | str, *parts: str) -> Path:
    """Join *parts* beneath *base_dir*, raising SecurityError on path traversal."""
    base = Path(base_dir).resolve()
    candidate = base
    for part in parts:
        if "\x00" in str(part):
            raise SecurityError("Path component contains null byte.")
        candidate = candidate / part
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise SecurityError(f"Path traversal detected outside {base}: {parts!r}") from exc
    return resolved


def ensure_private_dir(path: Path | str, mode: int = 0o700) -> Path:
    """Create a directory and apply restrictive permissions where supported."""
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    try:
        current = stat.S_IMODE(target.stat().st_mode)
        if current & 0o077:
            os.chmod(target, mode)
    except OSError:
        pass
    return target


def write_private_file(path: Path | str, content: str | bytes, mode: int = 0o600) -> Path:
    """Atomically write a file with restrictive permissions."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8") if isinstance(content, str) else content
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with contextlib.suppress(OSError):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
        with contextlib.suppress(OSError):
            os.chmod(target, mode)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return target


def has_insecure_permissions(path: Path | str) -> bool:
    """Return True if a file or directory is accessible by group or others."""
    target = Path(path)
    if not target.exists():
        return False
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
        return bool(mode & 0o077)
    except OSError:
        return False


def parse_env_file(path: Path | str) -> dict[str, str]:
    """Parse a simple ``KEY=VALUE`` .env file without shell execution."""
    target = Path(path)
    values: dict[str, str] = {}
    if not target.is_file():
        return values
    for raw_line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, val = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        values[key] = val
    return values


def _format_env_value(value: str) -> str:
    cleaned = str(value).replace("\r", "").replace("\n", "")
    if not cleaned:
        return ""
    if re.fullmatch(r"[A-Za-z0-9_.:/@+-]+", cleaned):
        return cleaned
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def write_env_file(path: Path | str, values: dict[str, str]) -> Path:
    """Atomically write a private .env file with ``0o600`` permissions."""
    lines = ["# RepoFlux private credentials — DO NOT COMMIT OR SHARE"]
    for key, value in values.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise SecurityError(f"Invalid environment variable name: {key!r}")
        lines.append(f"{key}={_format_env_value(value)}")
    lines.append("")
    return write_private_file(path, "\n".join(lines), mode=0o600)


def safe_extract_tar(
    archive_path: Path | str,
    dest_dir: Path | str,
    *,
    max_files: int = 5000,
    max_total_bytes: int = 256 * 1024 * 1024,
) -> list[Path]:
    """Safely extract a tar archive while blocking traversal, links, and zip bombs."""
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    total_bytes = 0

    with tarfile.open(archive_path, mode="r:*") as tf:
        members = tf.getmembers()
        if len(members) > max_files:
            raise SecurityError(
                f"Archive contains too many entries ({len(members)} > {max_files})."
            )
        for member in members:
            name = member.name
            if not name or name.startswith("/") or "\x00" in name:
                raise SecurityError(f"Illegal tar entry path: {name!r}")
            parts = Path(name).parts
            if ".." in parts:
                raise SecurityError(f"Tar path traversal rejected: {name!r}")
            if member.issym() or member.islnk():
                raise SecurityError(f"Tar symbolic/hard link rejected: {name!r}")
            if not (member.isfile() or member.isdir()):
                raise SecurityError(f"Unsupported special tar entry rejected: {name!r}")
            target = (dest / name).resolve()
            try:
                target.relative_to(dest)
            except ValueError as exc:
                raise SecurityError(f"Tar entry escapes destination: {name!r}") from exc
            if member.isfile():
                total_bytes += max(0, int(member.size))
                if total_bytes > max_total_bytes:
                    raise SecurityError("Archive exceeds maximum allowed extracted size.")
        for member in members:
            target = (dest / member.name).resolve()
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, length=65536)
                extracted.append(target)
    return extracted


def safe_extract_zip(
    archive_path: Path | str,
    dest_dir: Path | str,
    *,
    max_files: int = 5000,
    max_total_bytes: int = 256 * 1024 * 1024,
) -> list[Path]:
    """Safely extract a zip archive while blocking traversal, symlinks, and zip bombs."""
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    total_bytes = 0

    with zipfile.ZipFile(archive_path, mode="r") as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise SecurityError(f"Zip contains too many entries ({len(infos)} > {max_files}).")
        for info in infos:
            name = info.filename
            if not name or name.startswith("/") or name.startswith("\\") or "\x00" in name:
                raise SecurityError(f"Illegal zip entry path: {name!r}")
            if ".." in Path(name).parts:
                raise SecurityError(f"Zip path traversal rejected: {name!r}")
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == stat.S_IFLNK:
                raise SecurityError(f"Zip symlink rejected: {name!r}")
            target = (dest / name).resolve()
            try:
                target.relative_to(dest)
            except ValueError as exc:
                raise SecurityError(f"Zip entry escapes destination: {name!r}") from exc
            if not info.is_dir():
                total_bytes += max(0, int(info.file_size))
                if total_bytes > max_total_bytes:
                    raise SecurityError("Zip exceeds maximum allowed extracted size.")
        for info in infos:
            target = (dest / info.filename).resolve()
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out, length=65536)
                extracted.append(target)
    return extracted


def compute_sha256(file_path: Path | str) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with Path(file_path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(file_path: Path | str, expected_hex: str) -> bool:
    """Verify a file matches an expected SHA-256 hex digest in constant time."""
    expected = expected_hex.strip().lower()
    if not _SHA256_HEX_RE.match(expected):
        return False
    actual = compute_sha256(file_path).lower()
    return hmac.compare_digest(actual, expected)


def parse_sha256sums(content: str) -> dict[str, str]:
    """Parse a GNU ``sha256sum`` manifest into ``{filename: sha256_hex}``."""
    mapping: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([a-fA-F0-9]{64})\s+[* ]?(.+)$", line)
        if not match:
            continue
        digest = match.group(1).lower()
        filename = Path(match.group(2).strip()).name
        if filename:
            mapping[filename] = digest
    return mapping


@dataclass(frozen=True)
class SignatureResult:
    """Outcome of cryptographic detached signature verification."""

    verified: bool
    backend: str
    message: str


def verify_detached_signature(
    data_path: Path | str,
    sig_path: Path | str,
    key_path: Path | str,
    *,
    backend: str = "auto",
    expected_fingerprint: str | None = None,
) -> SignatureResult:
    """Verify a detached signature using ``openssl``, ``gpg``, or ``minisign``."""
    data = Path(data_path)
    sig = Path(sig_path)
    key = Path(key_path)
    if not data.is_file() or not sig.is_file() or not key.is_file():
        return SignatureResult(False, backend, "Data, signature, or trusted public key is missing.")

    chosen = backend.lower().strip()
    if chosen == "auto":
        suffix = sig.suffix.lower()
        if suffix == ".asc" and shutil.which("gpg"):
            chosen = "gpg"
        elif suffix == ".minisig" and shutil.which("minisign"):
            chosen = "minisign"
        elif shutil.which("openssl"):
            chosen = "openssl"
        elif shutil.which("gpg"):
            chosen = "gpg"
        elif shutil.which("minisign"):
            chosen = "minisign"
        else:
            return SignatureResult(
                False,
                "none",
                "No signature verification tool found (install openssl, gpg, or minisign).",
            )

    if chosen == "openssl":
        return _verify_openssl(data, sig, key)
    if chosen == "gpg":
        return _verify_gpg(data, sig, key, expected_fingerprint=expected_fingerprint)
    if chosen == "minisign":
        return _verify_minisign(data, sig, key)
    return SignatureResult(False, chosen, f"Unsupported signature backend: {chosen}")


def _verify_openssl(data: Path, sig: Path, key: Path) -> SignatureResult:
    openssl = shutil.which("openssl")
    if not openssl:
        return SignatureResult(False, "openssl", "openssl executable not found.")
    # Works for Ed25519/Ed448 raw-input signatures (OpenSSL 3.x & 1.1.1).
    attempts: list[list[str]] = [
        [
            openssl,
            "pkeyutl",
            "-verify",
            "-pubin",
            "-inkey",
            str(key),
            "-rawin",
            "-in",
            str(data),
            "-sigfile",
            str(sig),
        ],
        [
            openssl,
            "dgst",
            "-sha256",
            "-verify",
            str(key),
            "-signature",
            str(sig),
            str(data),
        ],
    ]
    last_err = "Signature verification failed."
    for cmd in attempts:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        except OSError as exc:
            return SignatureResult(False, "openssl", f"Failed to execute openssl: {exc}")
        if proc.returncode == 0:
            return SignatureResult(True, "openssl", "Verified with OpenSSL public key.")
        stderr = (proc.stderr or proc.stdout or "").strip()
        if stderr:
            last_err = stderr.splitlines()[-1]
    return SignatureResult(False, "openssl", f"OpenSSL verification failed: {last_err}")


def _verify_gpg(
    data: Path,
    sig: Path,
    key: Path,
    *,
    expected_fingerprint: str | None = None,
) -> SignatureResult:
    gpg = shutil.which("gpg")
    if not gpg:
        return SignatureResult(False, "gpg", "gpg executable not found.")
    with tempfile.TemporaryDirectory(prefix="repoflux-gpg-") as gpghome:
        os.chmod(gpghome, 0o700)
        imp = subprocess.run(
            [gpg, "--homedir", gpghome, "--batch", "--import", str(key)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if imp.returncode != 0:
            return SignatureResult(
                False, "gpg", f"Failed to import trusted GPG key: {imp.stderr.strip()}"
            )
        ver = subprocess.run(
            [
                gpg,
                "--homedir",
                gpghome,
                "--batch",
                "--status-fd=1",
                "--verify",
                str(sig),
                str(data),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if ver.returncode != 0 or "[GNUPG:] VALIDSIG " not in ver.stdout:
            return SignatureResult(False, "gpg", "GPG signature is invalid.")
        if expected_fingerprint:
            want = re.sub(r"\s+", "", expected_fingerprint).upper()
            matched = any(
                want in line.upper()
                for line in ver.stdout.splitlines()
                if line.startswith("[GNUPG:] VALIDSIG ")
            )
            if not matched:
                return SignatureResult(
                    False,
                    "gpg",
                    "GPG signature key fingerprint does not match expected fingerprint.",
                )
        return SignatureResult(True, "gpg", "Verified with trusted GPG key.")


def _verify_minisign(data: Path, sig: Path, key: Path) -> SignatureResult:
    minisign = shutil.which("minisign")
    if not minisign:
        return SignatureResult(False, "minisign", "minisign executable not found.")
    proc = subprocess.run(
        [minisign, "-V", "-p", str(key), "-x", str(sig), "-m", str(data)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode == 0:
        return SignatureResult(True, "minisign", "Verified with minisign public key.")
    return SignatureResult(
        False, "minisign", f"minisign verification failed: {proc.stderr.strip()}"
    )


def safe_dict_summary(data: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a dict with all string values scrubbed of secrets."""
    cleaned: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(v, dict):
            cleaned[k] = safe_dict_summary(v)
        elif isinstance(v, list):
            cleaned[k] = [redact_text(item) if isinstance(item, str) else item for item in v]
        elif isinstance(v, str):
            cleaned[k] = redact_text(v)
        else:
            cleaned[k] = v
    return cleaned


_ENC_MAGIC = b"RFENC1"  # 6-byte magic + 16-byte salt + 12-byte nonce + AES-256-GCM ciphertext/tag


def has_authenticated_encryption() -> bool:
    """Return True when ``cryptography`` is installed for authenticated credential encryption."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt  # noqa: F401

        return True
    except ImportError:
        return False


def encrypt_bytes(plaintext: bytes, passphrase: str) -> bytes:
    """Encrypt *plaintext* with AES-256-GCM using a Scrypt-derived key.

    Requires the ``cryptography`` library; raises ``SecurityError`` if unavailable.
    Never falls back to unauthenticated or plaintext output.
    """
    if not passphrase or len(passphrase) < 8:
        raise SecurityError("Backup encryption passphrase must be at least 8 characters long.")
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError as exc:
        raise SecurityError(
            "Encrypted credential backups require the `cryptography` package. "
            "Install it via `pip install 'repoflux[security]'` (Termux: `pkg install python-cryptography`)."
        ) from exc

    salt = os.urandom(16)
    nonce = os.urandom(12)
    kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1)
    key = kdf.derive(passphrase.encode("utf-8"))
    ct = AESGCM(key).encrypt(nonce, plaintext, associated_data=_ENC_MAGIC)
    return _ENC_MAGIC + salt + nonce + ct


def decrypt_bytes(blob: bytes, passphrase: str) -> bytes:
    """Decrypt bytes created by :func:`encrypt_bytes`."""
    if not passphrase:
        raise SecurityError("A passphrase is required to decrypt encrypted credential backup.")
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < 6 + 16 + 12 + 16:
        raise SecurityError("Encrypted backup payload is invalid or truncated.")
    if bytes(blob[:6]) != _ENC_MAGIC:
        raise SecurityError("Unsupported encrypted backup format header.")
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError as exc:
        raise SecurityError(
            "Decrypting credential backups requires the `cryptography` package. "
            "Install it via `pip install 'repoflux[security]'` (Termux: `pkg install python-cryptography`)."
        ) from exc

    salt = bytes(blob[6:22])
    nonce = bytes(blob[22:34])
    ct = bytes(blob[34:])
    kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1)
    key = kdf.derive(passphrase.encode("utf-8"))
    try:
        return AESGCM(key).decrypt(nonce, ct, associated_data=_ENC_MAGIC)
    except InvalidTag as exc:
        raise SecurityError(
            "Failed to decrypt credentials: wrong passphrase or tampered data."
        ) from exc


def sanitize_profile_name(name: str) -> str:
    """Validate and normalize a GitHub token profile name to ``[A-Z0-9_]``."""
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", str(name or "").strip()).strip("_").upper()
    if not cleaned or len(cleaned) > 32:
        raise SecurityError("Profile name must be 1-32 alphanumeric/underscore characters.")
    return cleaned


_PASSWORD_SCHEME = "scrypt"  # noqa: S105  # nosec B105
_PASSWORD_SCRYPT_N = 16384  # 16 MiB — memory-hard yet safe on Android Termux
_PASSWORD_SCRYPT_R = 8
_PASSWORD_SCRYPT_P = 1
_PASSWORD_DKLEN = 32
_PASSWORD_MIN_LEN = 8
_PASSWORD_MAX_LEN = 256


def hash_password(password: str, *, n: int = _PASSWORD_SCRYPT_N) -> str:
    """Hash an administrator password with stdlib ``hashlib.scrypt`` and a 128-bit random salt."""
    if not isinstance(password, str):
        raise SecurityError("Password must be a string.")
    if len(password) < _PASSWORD_MIN_LEN:
        raise SecurityError(f"Password must be at least {_PASSWORD_MIN_LEN} characters long.")
    if len(password) > _PASSWORD_MAX_LEN:
        raise SecurityError(f"Password must be at most {_PASSWORD_MAX_LEN} characters long.")
    salt = secrets.token_bytes(16)
    r, p = _PASSWORD_SCRYPT_R, _PASSWORD_SCRYPT_P
    maxmem = max(32 * 1024 * 1024, 256 * r * n)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=maxmem, dklen=_PASSWORD_DKLEN
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    dig_b64 = base64.urlsafe_b64encode(digest).decode("ascii")
    return f"{_PASSWORD_SCHEME}${n}${r}${p}${salt_b64}${dig_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify *password* against a stored ``scrypt`` hash in constant time."""
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    if not password or len(password) > _PASSWORD_MAX_LEN:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != _PASSWORD_SCHEME:
        return False
    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        if n < 1024 or n > 2**18 or r < 1 or r > 32 or p < 1 or p > 16:
            return False
        salt = base64.urlsafe_b64decode(parts[4].encode("ascii"))
        expected = base64.urlsafe_b64decode(parts[5].encode("ascii"))
        maxmem = max(32 * 1024 * 1024, 256 * r * n)
        derived = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=maxmem, dklen=len(expected)
        )
    except (ValueError, TypeError, OverflowError):
        return False
    return hmac.compare_digest(derived, expected)


def is_loopback_host(host: str | None) -> bool:
    """Return True when *host* resolves syntactically to a loopback bind address."""
    cleaned = str(host or "").strip().lower()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if cleaned in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def mask_secret(value: str | None, *, visible_tail: int = 4) -> str:
    """Return a masked display string showing at most the last *visible_tail* characters."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) <= visible_tail + 2:
        return "•" * len(raw)
    return "••••••••" + raw[-visible_tail:]


_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "cookie",
    "authorization",
    "api_key",
    "apikey",
    "csrf",
    "session_id",
    "private_key",
)
_SAFE_KEY_SUFFIXES = (
    "_configured",
    "_required",
    "_enabled",
    "_masked",
    "_count",
    "_seconds",
    "_minutes",
    "_at",
    "_url",
    "_path",
    "_label",
    "_type",
)


def _is_sensitive_key(key: str) -> bool:
    lk = key.strip().lower()
    if lk.endswith(_SAFE_KEY_SUFFIXES):
        return False
    return any(tok in lk for tok in _SENSITIVE_KEY_TOKENS)


def redact_mapping(value: Any, redactor: SecretRedactor | None = None) -> Any:
    """Recursively redact secrets inside JSON-like containers without mutating the input."""
    active = redactor or GLOBAL_REDACTOR
    if isinstance(value, str):
        return active.redact(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            sk = str(k)
            if _is_sensitive_key(sk) and isinstance(v, str) and v:
                out[sk] = "[REDACTED]"
            else:
                out[sk] = redact_mapping(v, active)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_mapping(item, active) for item in value]
    return value
