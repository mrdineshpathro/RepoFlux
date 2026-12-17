"""HTML pages, zero-CDN/PWA checks, CLI `repoflux web`, and v1.2.0 -> v1.3.0 migration tests."""

from __future__ import annotations

import io
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from repoflux import cli
from repoflux.config import CURRENT_CONFIG_VERSION, ConfigManager, validate_config
from repoflux.database import Database
from repoflux.discovery import DiscoveryEngine
from repoflux.migrations import (
    LATEST_SCHEMA_VERSION,
    _migration_001_initial,
    _migration_002_v1_1_0,
    _migration_003_v1_2_0,
)
from repoflux.web.routes.pages import _SECTION_TEMPLATES
from repoflux.web.server import WebServiceError, WebServiceManager

from tests.web.conftest import AuthedClient

INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
EXTERNAL_URL_RE = re.compile(r"https?://(cdn\.|unpkg\.|fonts\.googleapis|cdnjs\.)", re.IGNORECASE)


def test_all_html_pages_redirect_unauth_and_render_offline_safe(
    client: TestClient, authed: AuthedClient
) -> None:
    # Unauthenticated access to / and /settings redirects to /login.
    with TestClient(client.app, base_url="http://127.0.0.1:8080") as anon:
        for p in ("/", "/settings", "/repositories"):
            r = anon.get(p, follow_redirects=False)
            assert r.status_code == 302 and r.headers["location"] == "/login"
        login_html = anon.get("/login")
        assert login_html.status_code == 200
        assert not INLINE_SCRIPT_RE.search(login_html.text)
        assert not EXTERNAL_URL_RE.search(login_html.text)
        assert 'name="viewport"' in login_html.text

        # PWA public routes work offline / unauthenticated.
        man = anon.get("/manifest.json")
        assert man.status_code == 200
        assert man.json()["short_name"] == "RepoFlux"
        sw = anon.get("/service-worker.js")
        assert sw.status_code == 200
        assert sw.headers.get("service-worker-allowed") == "/"
        assert "CLEAR_CACHES" in sw.text
        assert "/api/" in sw.text
        assert "/login" in sw.text
        off = anon.get("/offline")
        assert off.status_code == 200

    # Authenticated rendering of all 21 sections.
    assert len(_SECTION_TEMPLATES) == 21
    for sec in _SECTION_TEMPLATES:
        url = "/" if sec == "overview" else f"/{sec}"
        r = authed.client.get(url)
        assert r.status_code == 200, f"{url} -> {r.status_code}"
        assert f'data-section="{sec}"' in r.text
        assert 'name="viewport"' in r.text
        assert "mobile-nav" in r.text
        assert "no-store" in r.headers.get("cache-control", "")
        assert not INLINE_SCRIPT_RE.search(r.text), f"Inline script found on {url}"
        assert not EXTERNAL_URL_RE.search(r.text), f"External CDN found on {url}"


def test_discovery_keywords_wired_into_build_queries(web_home: Path) -> None:
    cm = ConfigManager(home=web_home)
    cfg = cm.load()
    cfg.discovery["keywords"] = ["termux-recon", "apk-analyzer"]
    db = Database(cfg.paths.db_file)
    try:
        eng = DiscoveryEngine(cfg, db, github=None)  # type: ignore[arg-type]
        queries = eng.build_queries(cfg.categories_registry.load_enabled())
        joined = "\n".join(str(q.query if hasattr(q, "query") else q) for q in queries)
        assert "termux-recon" in joined
        assert "apk-analyzer" in joined
    finally:
        db.close()


def test_cli_web_commands_and_non_loopback_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "cli_web_home"
    base = ["--home", str(home), "--quiet"]

    assert cli.main([*base, "web", "status", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["host"] == "127.0.0.1"
    assert st["port"] == 8080
    assert st["running"] is False
    assert st["admin_configured"] is False

    # Doctor checks run cleanly (no error checks).
    assert cli.main([*base, "web", "doctor", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True

    # Non-loopback host refused before allow_remote_access & admin password.
    cm = ConfigManager(home=home)
    cfg = cm.load()
    db = Database(cfg.paths.db_file)
    try:
        wm = WebServiceManager(cfg, cm, db)
        with pytest.raises(WebServiceError):
            wm.validate_bind_security("0.0.0.0", 8080)  # noqa: S104
    finally:
        db.close()

    # Password reset via stdin (never in argv).
    monkeypatch.setattr("sys.stdin", io.StringIO("CliResetPass!2026\n"))
    assert (
        cli.main([*base, "web", "password-reset", "--username", "admin", "--password-stdin"]) == 0
    )
    capsys.readouterr()

    assert cli.main([*base, "web", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["admin_configured"] is True

    # Logs command redacts secrets from web.log.
    web_log = home / "logs" / "web.log"
    web_log.parent.mkdir(parents=True, exist_ok=True)
    web_log.write_text(
        "INFO startup ok ghp_VerySecretToken1234567890abcdef12345\n", encoding="utf-8"
    )
    assert cli.main([*base, "web", "logs", "--lines", "10"]) == 0
    out = capsys.readouterr().out
    assert "ghp_VerySecretToken1234567890abcdef12345" not in out

    # Disable prevents starting; enable re-enables.
    assert cli.main([*base, "web", "disable", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False
    assert cli.main([*base, "web", "start"]) != 0
    capsys.readouterr()
    assert cli.main([*base, "web", "enable", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is True
    assert cli.main([*base, "web", "stop", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["stopped"] is False


def test_real_v1_2_0_to_v1_3_0_migration_preserves_data(tmp_path: Path) -> None:
    assert CURRENT_CONFIG_VERSION == 4
    assert LATEST_SCHEMA_VERSION == 4

    home = tmp_path / "migrated_v13"
    baseline = Path("/tmp/repoflux-v1.2.0-baseline/home")
    if (baseline / "data" / "repoflux.db").is_file() and (
        baseline / "config" / "config.yaml"
    ).is_file():
        shutil.copytree(baseline, home)
    else:
        (home / "data").mkdir(parents=True)
        (home / "config").mkdir(parents=True)
        (home / "config" / "config.yaml").write_text(
            "config_version: 3\ndiscovery:\n  minimum_stars: 33\n", encoding="utf-8"
        )
        (home / "config" / ".env").write_text("TELEGRAM_CHAT_ID=12345\n", encoding="utf-8")
        conn = sqlite3.connect(home / "data" / "repoflux.db")
        _migration_001_initial(conn)
        _migration_002_v1_1_0(conn)
        _migration_003_v1_2_0(conn)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO schema_migrations VALUES (?, ?, '2026-12-16T00:00:00Z')",
            [(1, "initial"), (2, "v1_1_0"), (3, "v1_2_0")],
        )
        conn.execute(
            """
            INSERT INTO repositories (
                github_id, full_name, owner, name, url, stars, forks, open_issues, watchers,
                size_kb, is_fork, is_archived, is_disabled, discovery_category, discovery_mode,
                discovered_at, first_seen_at, last_seen_at, selected, screenshot_status,
                delivery_status, pipeline_stage, telegram_message_id, link_message_id,
                telegram_chat_id, delivered_at
            ) VALUES (626262, 'v12org/v12-tool', 'v12org', 'v12-tool',
                      'https://github.com/v12org/v12-tool', 300, 15, 2, 300, 120,
                      0, 0, 0, 'cybersecurity', 'category',
                      '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z',
                      1, 'captured', 'delivered', 'fully_delivered', 999, 999,
                      '12345', '2026-12-16T00:05:00Z')
            """
        )
        conn.commit()
        conn.close()

    cm = ConfigManager(home=home)
    cfg = cm.load()
    assert cfg.data["config_version"] == 4
    assert cfg.web["host"] == "127.0.0.1"
    assert cfg.web["port"] == 8080
    assert cfg.web["allow_remote_access"] is False
    validate_config(cfg.data)

    db = Database(cfg.paths.db_file)
    try:
        applied = db.initialize(backup_before_migration=True)
        assert applied == [4]
        assert db.schema_version() == 4
        assert db.last_migration_backup is not None and db.last_migration_backup.is_file()
        repo = db.get_repository(626262)
        assert repo is not None
        assert repo["full_name"] == "v12org/v12-tool"
        assert repo["pipeline_stage"] == "fully_delivered"
        assert repo["telegram_message_id"] == 999
        assert repo["link_message_id"] == 999
        assert db.is_duplicate_handled(626262) is True
        assert db.has_any_web_user() is False
        ok, _ = db.check_integrity()
        assert ok is True
    finally:
        db.close()
