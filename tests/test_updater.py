"""Tests for SemVer comparison, verified updates, rollback, and data preservation."""

from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.discovery import normalize_github_repo
from repoflux.security import compute_sha256
from repoflux.updater import SemVer, UpdateError, UpdateManager

from tests.conftest import make_raw_github_repo, make_test_png


class StubReleaseGitHub:
    def __init__(self, releases: list[dict]) -> None:
        self._releases = releases

    def list_releases(self, _o: str, _r: str, **_kw) -> list[dict]:
        return list(self._releases)

    def close(self) -> None:
        pass


def _build_release_tarball(dest: Path, version: str) -> Path:
    """Create a minimal valid RepoFlux release tarball containing the repoflux package."""
    root = Path(__file__).resolve().parent.parent
    with tarfile.open(dest, "w:gz") as tf:
        tf.add(root / "repoflux", arcname=f"repoflux-{version}/repoflux")
    return dest


def test_semver_ordering() -> None:
    assert SemVer.parse("v1.0.0-alpha.1") < SemVer.parse("v1.0.0-beta.1")
    assert SemVer.parse("1.0.0-beta.2") < SemVer.parse("1.0.0")
    assert SemVer.parse("1.0.0") < SemVer.parse("1.0.1")
    assert SemVer.parse("1.0.9") < SemVer.parse("1.1.0")
    assert SemVer.parse("1.9.9") < SemVer.parse("2.0.0")
    assert SemVer.parse("1.0.0+build1") == SemVer.parse("1.0.0+build2")


def test_channel_filtering_stable_vs_beta(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    releases = [
        {
            "tag_name": "v1.2.0-beta.1",
            "prerelease": True,
            "draft": False,
            "body": "beta notes",
            "assets": [],
        },
        {
            "tag_name": "v1.1.0",
            "prerelease": False,
            "draft": False,
            "body": "stable notes",
            "assets": [],
        },
        {"tag_name": "v2.0.0", "prerelease": False, "draft": True, "body": "draft", "assets": []},
    ]
    mgr = UpdateManager(
        config, config_manager, db, github=StubReleaseGitHub(releases), current_version="1.0.0"
    )  # type: ignore[arg-type]
    stable = mgr.check_for_update(channel="stable")
    assert stable.update_available is True
    assert stable.latest_version == "1.1.0"

    beta = mgr.check_for_update(channel="beta")
    assert beta.update_available is True
    assert beta.latest_version == "1.2.0-beta.1"


def test_update_fails_closed_without_signature_and_on_bad_checksum(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database, tmp_path: Path
) -> None:
    tar = _build_release_tarball(tmp_path / "repoflux-1.1.0.tar.gz", "1.1.0")
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(f"{compute_sha256(tar)}  {tar.name}\n", encoding="utf-8")
    files = {tar.name: tar, "SHA256SUMS": sums}

    releases = [
        {
            "tag_name": "v1.1.0",
            "prerelease": False,
            "draft": False,
            "assets": [
                {
                    "name": tar.name,
                    "browser_download_url": f"https://github.com/mrdineshpathro/RepoFlux/releases/download/v1.1.0/{tar.name}",
                },
                {
                    "name": "SHA256SUMS",
                    "browser_download_url": "https://github.com/mrdineshpathro/RepoFlux/releases/download/v1.1.0/SHA256SUMS",
                },
            ],
        }
    ]

    def dl(url: str, dest: Path) -> Path:
        name = Path(url).name
        shutil.copyfile(files[name], dest)
        return dest

    mgr = UpdateManager(
        config,
        config_manager,
        db,
        github=StubReleaseGitHub(releases),
        current_version="1.0.0",
        downloader=dl,
    )  # type: ignore[arg-type]
    with pytest.raises(UpdateError, match="unverified release"):
        mgr.apply_update(allow_unsigned=False)

    # Tamper checksum and test --allow-unsigned still rejects bad SHA-256.
    sums.write_text(f"{'0' * 64}  {tar.name}\n", encoding="utf-8")
    with pytest.raises(UpdateError, match="SHA-256 checksum mismatch"):
        mgr.apply_update(allow_unsigned=True)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl CLI required")
def test_signed_update_preserves_data_and_rolls_back_on_failure(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database, tmp_path: Path
) -> None:
    # Seed user data that MUST survive updates and rollbacks.
    repo = normalize_github_repo(make_raw_github_repo(4242, owner="alice", name="keepme"))
    assert repo is not None
    db.upsert_repository(repo, category="osint")
    db.select_and_enqueue_screenshot(4242)
    env_before = config.paths.env_file.read_text(encoding="utf-8")
    shot_dir = config.paths.repositories_dir / "alice_keepme_4242"
    shot_dir.mkdir(parents=True, exist_ok=True)
    shot_file = shot_dir / "screenshot.png"
    shot_file.write_bytes(make_test_png(64, 64))

    # Generate Ed25519 keypair.
    priv = tmp_path / "priv.pem"
    pub = config.paths.trusted_keys_dir / "release-signing.pub"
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

    def make_signed_release(ver: str) -> tuple[list[dict], dict[str, Path]]:
        tar = _build_release_tarball(tmp_path / f"repoflux-{ver}.tar.gz", ver)
        sums = tmp_path / f"SHA256SUMS-{ver}"
        sums.write_text(f"{compute_sha256(tar)}  {tar.name}\n", encoding="utf-8")
        sig = tmp_path / f"SHA256SUMS-{ver}.sig"
        subprocess.run(
            [
                "openssl",
                "pkeyutl",
                "-sign",
                "-inkey",
                str(priv),
                "-rawin",
                "-in",
                str(sums),
                "-out",
                str(sig),
            ],
            check=True,
            capture_output=True,
        )
        base = f"https://github.com/mrdineshpathro/RepoFlux/releases/download/v{ver}"
        rel = [
            {
                "tag_name": f"v{ver}",
                "prerelease": False,
                "draft": False,
                "assets": [
                    {"name": tar.name, "browser_download_url": f"{base}/{tar.name}"},
                    {"name": "SHA256SUMS", "browser_download_url": f"{base}/SHA256SUMS"},
                    {"name": "SHA256SUMS.sig", "browser_download_url": f"{base}/SHA256SUMS.sig"},
                ],
            }
        ]
        return rel, {tar.name: tar, "SHA256SUMS": sums, "SHA256SUMS.sig": sig}

    rel_11, files_11 = make_signed_release("1.1.0")
    mgr = UpdateManager(
        config,
        config_manager,
        db,
        github=StubReleaseGitHub(rel_11),  # type: ignore[arg-type]
        current_version="1.0.0",
        downloader=lambda u, d: Path(shutil.copyfile(files_11[Path(u).name], d)),
    )
    res = mgr.apply_update()
    assert res.updated is True
    assert res.signature_verified is True
    assert res.current_version == "1.1.0"
    assert (config.paths.releases_dir / "current").resolve() == (
        config.paths.releases_dir / "v1.1.0"
    ).resolve()

    # Verify ALL user data preserved.
    assert config.paths.env_file.read_text(encoding="utf-8") == env_before
    assert db.get_repository(4242) is not None
    assert shot_file.is_file()
    assert db.list_queue() != []

    # Simulate failed health check upgrading to 1.2.0 -> must automatically roll back to 1.1.0.
    rel_12, files_12 = make_signed_release("1.2.0")
    mgr_fail = UpdateManager(
        config,
        config_manager,
        db,
        github=StubReleaseGitHub(rel_12),  # type: ignore[arg-type]
        current_version="1.1.0",
        downloader=lambda u, d: Path(shutil.copyfile(files_12[Path(u).name], d)),
        health_check_fn=lambda _s, _v: (False, "simulated crash"),
    )
    with pytest.raises(UpdateError, match="rolled back"):
        mgr_fail.apply_update()
    assert (config.paths.releases_dir / "current").resolve() == (
        config.paths.releases_dir / "v1.1.0"
    ).resolve()
    assert not (config.paths.releases_dir / "v1.2.0").exists()

    # Successful upgrade to 1.2.0, then manual rollback to 1.1.0.
    mgr_ok = UpdateManager(
        config,
        config_manager,
        db,
        github=StubReleaseGitHub(rel_12),  # type: ignore[arg-type]
        current_version="1.1.0",
        downloader=lambda u, d: Path(shutil.copyfile(files_12[Path(u).name], d)),
    )
    assert mgr_ok.apply_update().current_version == "1.2.0"
    rb = mgr_ok.rollback()
    assert rb.rolled_back is True
    assert rb.current_version == "1.1.0"
    assert (config.paths.releases_dir / "current").resolve() == (
        config.paths.releases_dir / "v1.1.0"
    ).resolve()


def test_interrupted_update_recovery(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    stale = config.paths.releases_dir / "v9.9.9"
    stale.mkdir(parents=True)
    state_file = config.paths.releases_dir / "update-state.json"
    state_file.write_text(
        json.dumps({"phase": "staging", "staged_dir": str(stale)}), encoding="utf-8"
    )
    mgr = UpdateManager(config, config_manager, db)
    msg = mgr.recover_interrupted_update()
    assert msg is not None and "staging" in msg
    assert not stale.exists()
    assert not state_file.exists()
