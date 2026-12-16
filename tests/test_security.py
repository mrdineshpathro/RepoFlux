"""Tests for URL validation, traversal protection, archive safety, redaction, and signatures."""

from __future__ import annotations

import io
import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest
from repoflux.logger import configure_logging
from repoflux.security import (
    GLOBAL_REDACTOR,
    SecretRedactor,
    SecurityError,
    has_insecure_permissions,
    parse_env_file,
    safe_extract_tar,
    safe_extract_zip,
    safe_join,
    sanitize_filename,
    validate_github_release_asset_url,
    validate_github_repo_url,
    verify_detached_signature,
    write_env_file,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://github.com/torvalds/linux", "https://github.com/torvalds/linux"),
        (
            "https://github.com/mrdineshpathro/RepoFlux.git",
            "https://github.com/mrdineshpathro/RepoFlux",
        ),
        ("https://GITHUB.COM/a_b-1/tool.py", "https://github.com/a_b-1/tool.py"),
    ],
)
def test_validate_github_repo_url_valid(raw: str, expected: str) -> None:
    assert validate_github_repo_url(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "http://github.com/a/b",
        "https://evil.com/a/b",
        "https://user:pass@github.com/a/b",
        "https://github.com:443/a/b",
        "https://github.com/a/b?foo=bar",
        "https://github.com/a/b#frag",
        "https://github.com/a/b/issues",
        "https://github.com/../etc",
        "https://github.com/a/b\nInjected",
        "javascript:alert(1)",
    ],
)
def test_validate_github_repo_url_rejects_hostile(bad: str) -> None:
    with pytest.raises(SecurityError):
        validate_github_repo_url(bad)


def test_release_asset_url_allowlist() -> None:
    assert validate_github_release_asset_url(
        "https://github.com/mrdineshpathro/RepoFlux/releases/download/v1.0.0/SHA256SUMS"
    ).startswith("https://")
    with pytest.raises(SecurityError):
        validate_github_release_asset_url("http://github.com/a/b")
    with pytest.raises(SecurityError):
        validate_github_release_asset_url("https://attacker.example/SHA256SUMS")


def test_safe_join_and_sanitize() -> None:
    base = Path("/tmp/repoflux-base-check")
    assert str(safe_join(base, "alice_repo_1")).endswith("alice_repo_1")
    with pytest.raises(SecurityError):
        safe_join(base, "..", "etc", "passwd")
    assert sanitize_filename("../../evil name!@#") == "evil_name"


def test_safe_extract_tar_and_zip_block_traversal_and_symlinks(tmp_path: Path) -> None:
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        info = tarfile.TarInfo("../escape.txt")
        data = b"pwn"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(SecurityError):
        safe_extract_tar(evil_tar, tmp_path / "out1")

    sym_tar = tmp_path / "sym.tar.gz"
    with tarfile.open(sym_tar, "w:gz") as tf:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(SecurityError):
        safe_extract_tar(sym_tar, tmp_path / "out2")

    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "pwn")
    with pytest.raises(SecurityError):
        safe_extract_zip(evil_zip, tmp_path / "out3")


def test_secret_redaction_and_env_permissions(tmp_path: Path) -> None:
    redactor = SecretRedactor()
    redactor.register("my-custom-secret-value-99")
    sample = (
        "Authorization: Bearer ghp_AbCdEfGhIjKlMnOpQrStUvWxYz123456 "
        "https://api.telegram.org/bot123456789:AABBCCDDEEFFGGHHIIJJKKLLMMNNOOPP/getMe "
        "custom=my-custom-secret-value-99"
    )
    cleaned = redactor.redact(sample)
    assert "ghp_AbCd" not in cleaned
    assert "AABBCCDD" not in cleaned
    assert "my-custom-secret" not in cleaned

    # Logger redaction including traceback.
    GLOBAL_REDACTOR.register("topsecret-token-xyz123")
    log_dir = tmp_path / "logs"
    logger = configure_logging(log_dir, quiet=True)
    try:
        raise ValueError("boom with topsecret-token-xyz123")
    except ValueError:
        logger.exception("failed using %s", "topsecret-token-xyz123")
    content = (log_dir / "repoflux.log").read_text(encoding="utf-8")
    assert "topsecret-token-xyz123" not in content
    assert "[REDACTED]" in content

    # .env write permissions.
    env_file = tmp_path / ".env"
    write_env_file(env_file, {"GITHUB_TOKEN": "tok_123", "NOTE": "hello world"})
    assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600
    assert has_insecure_permissions(env_file) is False
    parsed = parse_env_file(env_file)
    assert parsed == {"GITHUB_TOKEN": "tok_123", "NOTE": "hello world"}


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl CLI required")
def test_openssl_ed25519_signature_verification(tmp_path: Path) -> None:
    priv = tmp_path / "priv.pem"
    pub = tmp_path / "pub.pem"
    data = tmp_path / "SHA256SUMS"
    sig = tmp_path / "SHA256SUMS.sig"
    data.write_text("abc123  repoflux-1.1.0-py3-none-any.whl\n", encoding="utf-8")

    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(priv)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "openssl",
            "pkeyutl",
            "-sign",
            "-inkey",
            str(priv),
            "-rawin",
            "-in",
            str(data),
            "-out",
            str(sig),
        ],
        check=True,
        capture_output=True,
    )

    ok = verify_detached_signature(data, sig, pub, backend="openssl")
    assert ok.verified is True

    data.write_text("tampered  repoflux-1.1.0-py3-none-any.whl\n", encoding="utf-8")
    bad = verify_detached_signature(data, sig, pub, backend="openssl")
    assert bad.verified is False
