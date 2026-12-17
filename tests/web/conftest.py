"""Shared fixtures for RepoFlux v1.3.0 web dashboard tests."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from repoflux.config import ConfigManager
from repoflux.database import Database
from repoflux.web.app import create_app
from repoflux.web.state import WebRuntime

ADMIN_USER = "admin"
ADMIN_PASS = "StrongPass!2026"
BASE_URL = "http://127.0.0.1:8080"


@dataclass
class AuthedClient:
    client: TestClient
    csrf: str
    runtime: WebRuntime
    home: Path

    @property
    def headers(self) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf}


@pytest.fixture()
def web_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "rf_web_home"
    monkeypatch.setenv("REPOFLUX_HOME", str(home))
    cm = ConfigManager(home=home)
    cfg = cm.ensure_initialized()
    # Write placeholder credentials to verify they are NEVER leaked by web responses/logs.
    cfg.paths.env_file.write_text(
        "GITHUB_TOKEN=ghp_SuperSecretTokenValue1234567890abcdef\n"
        "TELEGRAM_BOT_TOKEN=999888777:AAHSecretBotTokenValue1234567890abcd\n"
        "TELEGRAM_CHAT_ID=-1009988776655\n"
        "TELEGRAM_BOT_USERNAME=PostRepo_bot\n",
        encoding="utf-8",
    )
    db = Database(cfg.paths.db_file)
    db.initialize()
    db.close()
    return home


@pytest.fixture()
def web_runtime(web_home: Path) -> Iterator[WebRuntime]:
    rt = WebRuntime(home=web_home)
    try:
        yield rt
    finally:
        rt.shutdown()


@pytest.fixture()
def client(web_runtime: WebRuntime) -> Iterator[TestClient]:
    app = create_app(runtime=web_runtime, rate_limit_per_minute=2000)
    with TestClient(app, base_url=BASE_URL) as tc:
        yield tc


@pytest.fixture()
def authed(client: TestClient, web_runtime: WebRuntime, web_home: Path) -> AuthedClient:
    res = client.post(
        "/api/v1/auth/setup",
        json={"username": ADMIN_USER, "password": ADMIN_PASS},
    )
    assert res.status_code in (200, 201), res.text
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    data = me.json()
    assert data["authenticated"] is True
    assert data["csrf_token"]
    return AuthedClient(client=client, csrf=data["csrf_token"], runtime=web_runtime, home=web_home)
