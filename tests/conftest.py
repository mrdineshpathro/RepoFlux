"""Shared pytest fixtures and pure-Python test helpers for RepoFlux."""

from __future__ import annotations

import json
import struct
import zlib
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from repoflux.config import ConfigManager, Credentials, RepoFluxConfig
from repoflux.database import Database
from repoflux.security import GLOBAL_REDACTOR
from repoflux.utils import to_iso, utc_now


@pytest.fixture(autouse=True)
def _clean_env_and_redactor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent ambient REPOFLUX_/credential env vars from leaking into unit tests."""
    import os

    for key in list(os.environ.keys()):
        if key.startswith("REPOFLUX_") or key in {
            "GITHUB_TOKEN",
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "TELEGRAM_BOT_USERNAME",
            "TELEGRAM_AUTHORIZED_USER_IDS",
        }:
            monkeypatch.delenv(key, raising=False)
    GLOBAL_REDACTOR.clear()


@pytest.fixture()
def rf_home(tmp_path: Path) -> Path:
    home = tmp_path / "repoflux_home"
    home.mkdir(mode=0o700)
    return home


@pytest.fixture()
def config_manager(rf_home: Path) -> ConfigManager:
    cm = ConfigManager(home=rf_home)
    cm.ensure_initialized()
    return cm


@pytest.fixture()
def config(config_manager: ConfigManager) -> RepoFluxConfig:
    config_manager.save_credentials(
        Credentials(
            github_token="ghp_TestToken00000000000000000000000001",
            telegram_bot_token="123456789:AABBCCDDEEFFGGHHIIJJKKLLMMNNOOPPQQRRSSTT",
            telegram_chat_id="987654321",
            telegram_bot_username="PostRepo_bot",
            telegram_authorized_user_ids=["987654321"],
        )
    )
    return config_manager.load(ensure_dirs=True)


@pytest.fixture()
def db(config: RepoFluxConfig) -> Database:
    database = Database(config.paths.db_file)
    database.initialize()
    try:
        yield database
    finally:
        database.close()


@dataclass
class FakeResponse:
    """Minimal requests.Response stub for mocked HTTP tests."""

    status_code: int = 200
    payload: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    text_body: str | None = None
    url: str = "https://api.github.com/"

    @property
    def text(self) -> str:
        if self.text_body is not None:
            return self.text_body
        if self.payload is None:
            return ""
        return json.dumps(self.payload)

    def json(self) -> Any:
        if self.text_body is not None:
            return json.loads(self.text_body)
        return self.payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def make_raw_github_repo(
    github_id: int = 1001,
    owner: str = "alice",
    name: str = "sec-scanner",
    *,
    stars: int = 250,
    forks: int = 40,
    language: str = "Python",
    topics: list[str] | None = None,
    description: str = "Open-source cybersecurity scanning utility",
    created_days_ago: int = 5,
    pushed_days_ago: int = 1,
    fork: bool = False,
    archived: bool = False,
    disabled: bool = False,
    private: bool = False,
    size: int = 512,
    license_spdx: str | None = "MIT",
) -> dict[str, Any]:
    now = utc_now()
    created = to_iso(now - timedelta(days=created_days_ago))
    pushed = to_iso(now - timedelta(days=pushed_days_ago))
    return {
        "id": github_id,
        "name": name,
        "full_name": f"{owner}/{name}",
        "private": private,
        "owner": {"login": owner},
        "html_url": f"https://github.com/{owner}/{name}",
        "description": description,
        "fork": fork,
        "archived": archived,
        "disabled": disabled,
        "size": size,
        "stargazers_count": stars,
        "watchers_count": stars,
        "forks_count": forks,
        "open_issues_count": 3,
        "language": language,
        "topics": topics if topics is not None else ["cybersecurity", "bug-bounty"],
        "license": {"spdx_id": license_spdx} if license_spdx else None,
        "default_branch": "main",
        "created_at": created,
        "updated_at": pushed,
        "pushed_at": pushed,
    }


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def make_test_png(
    width: int = 1080, height: int = 1920, *, blank: bool = False, pad_bytes: int = 0
) -> bytes:
    """Generate a valid RGB PNG in pure Python (either textured gradient or solid blank)."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    rows = bytearray()
    if blank:
        solid_row = b"\x00" + (b"\x0d\x11\x17" * width)
        rows.extend(solid_row * height)
    else:
        # Build fast non-uniform vertical/horizontal stripe pattern with high luminance variance.
        for y in range(height):
            r = (y * 255) // max(1, height - 1)
            band = 240 if (y // 40) % 2 == 0 else 20
            row = bytearray(1 + width * 3)
            row[0] = 0
            chunk = bytes([r, band, (255 - r)]) * 30
            # Tile horizontally with alternating accent.
            alt = bytes([band, 200, 90]) * 30
            unit = chunk + alt  # 60 px = 180 bytes
            reps = (width * 3) // len(unit) + 1
            row[1:] = (unit * reps)[: width * 3]
            rows.extend(row)
    compressed = zlib.compress(bytes(rows), level=1)
    chunks = [
        b"\x89PNG\r\n\x1a\n",
        _png_chunk(b"IHDR", ihdr),
        _png_chunk(b"IDAT", compressed),
    ]
    if pad_bytes > 0:
        chunks.append(_png_chunk(b"tEXt", b"Comment\x00" + (b"x" * pad_bytes)))
    chunks.append(_png_chunk(b"IEND", b""))
    return b"".join(chunks)
