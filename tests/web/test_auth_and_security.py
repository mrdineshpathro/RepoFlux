"""Authentication, CSRF, session, middleware, traversal, and redaction tests (§32)."""

from __future__ import annotations

import logging
from copy import deepcopy
from pathlib import Path

from fastapi.testclient import TestClient
from repoflux.security import hash_password, verify_password
from repoflux.web.app import create_app
from repoflux.web.auth import AuthService, hash_session_token
from repoflux.web.state import WebRuntime

from tests.web.conftest import ADMIN_PASS, ADMIN_USER, BASE_URL, AuthedClient


def test_password_hashing_uses_salted_scrypt() -> None:
    h1 = hash_password("MySecurePass123!")
    h2 = hash_password("MySecurePass123!")
    assert h1.startswith("scrypt$16384$8$1$")
    assert h1 != h2
    assert verify_password("MySecurePass123!", h1) is True
    assert verify_password("WrongPassword123!", h1) is False


def test_unauthenticated_access_blocked_and_minimal_health(
    client: TestClient, web_runtime: WebRuntime
) -> None:
    # Minimal health probe is reachable unauthenticated without exposing stats/secrets.
    health = client.get("/api/v1/status/health")
    assert health.status_code == 200
    body = health.json()
    assert body.get("status") in {"ok", "degraded", "healthy"}
    assert "ghp_" not in health.text
    assert "999888777" not in health.text

    # Before setup, /me indicates needs_setup=True and authenticated=False.
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["authenticated"] is False
    assert me.json()["needs_setup"] is True

    # Protected GET endpoints and SSE streams return 401.
    for path in (
        "/api/v1/status/overview",
        "/api/v1/repositories",
        "/api/v1/settings",
        "/api/v1/telegram/status",
        "/api/v1/backups",
        "/api/v1/logs",
        "/api/v1/events/recent",
        "/api/v1/events/stream",
        "/api/v1/logs/stream",
        "/api/v1/system/metrics",
        "/api/v1/system/audit",
        "/api/v1/updates/status",
        "/api/v1/docs",
    ):
        r = client.get(path)
        assert r.status_code == 401, f"{path} returned {r.status_code}"

    # No default password works (409 setup-required or 401 unauthorized).
    for pw in ("admin", "admin123", "password", "repoflux"):
        assert client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": pw}
        ).status_code in (401, 409)


def test_setup_once_session_cookie_flags_csrf_logout_and_password_change(
    client: TestClient, web_runtime: WebRuntime
) -> None:
    # Reject short password and bad username.
    assert client.post(
        "/api/v1/auth/setup", json={"username": "ad", "password": ADMIN_PASS}
    ).status_code in (400, 422)
    assert client.post(
        "/api/v1/auth/setup", json={"username": "admin", "password": "short"}
    ).status_code in (400, 422)

    r = client.post("/api/v1/auth/setup", json={"username": ADMIN_USER, "password": ADMIN_PASS})
    assert r.status_code in (200, 201)
    set_cookie = r.headers.get("set-cookie", "").lower()
    assert "rf_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    # Raw session token is NOT stored verbatim in SQLite (SHA-256 hash only).
    raw_tok = client.cookies.get("rf_session")
    assert raw_tok
    with web_runtime.db.readonly() as conn:
        row = conn.execute("SELECT token_hash FROM web_sessions LIMIT 1").fetchone()
    assert row is not None
    assert row[0] == hash_session_token(raw_tok)
    assert row[0] != raw_tok

    # Second setup attempt is rejected with 409.
    assert (
        client.post(
            "/api/v1/auth/setup", json={"username": "admin2", "password": ADMIN_PASS}
        ).status_code
        == 409
    )

    # CSRF is required for mutating endpoints.
    csrf = client.get("/api/v1/auth/me").json()["csrf_token"]
    assert client.post("/api/v1/discovery/pause").status_code == 403
    assert (
        client.post("/api/v1/discovery/pause", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    )
    assert client.post("/api/v1/discovery/pause", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert (
        client.post("/api/v1/discovery/resume", headers={"X-CSRF-Token": csrf}).status_code == 200
    )

    # Open a second session and verify password change revokes the first session.
    app = client.app
    with TestClient(app, base_url=BASE_URL) as tc2:
        r2 = tc2.post("/api/v1/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASS})
        assert r2.status_code == 200
        csrf2 = tc2.get("/api/v1/auth/me").json()["csrf_token"]
        new_pw = "RotatedPass!2026"
        cp = tc2.post(
            "/api/v1/auth/password",
            json={"current_password": ADMIN_PASS, "new_password": new_pw},
            headers={"X-CSRF-Token": csrf2},
        )
        assert cp.status_code == 200
        # First client's old session is now invalid.
        assert client.get("/api/v1/status/overview").status_code == 401
        # Logout invalidates tc2's session too.
        new_csrf = cp.json().get("csrf_token") or tc2.get("/api/v1/auth/me").json()["csrf_token"]
        assert (
            tc2.post("/api/v1/auth/logout", headers={"X-CSRF-Token": new_csrf}).status_code == 200
        )
        assert tc2.get("/api/v1/status/overview").status_code == 401


def test_login_lockout_and_session_expiration(web_runtime: WebRuntime) -> None:
    am = AuthService(web_runtime.db, session_timeout_minutes=0)
    sess, tok = am.setup_admin("admin", ADMIN_PASS)
    assert sess.username == "admin"
    # Backdate expires_at to verify expiration check.
    with web_runtime.db.transaction() as conn:
        conn.execute("UPDATE web_sessions SET expires_at = '2000-01-01T00:00:00Z'")
    assert am.validate_session(tok) is None

    app = create_app(runtime=web_runtime, rate_limit_per_minute=2000)
    with TestClient(app, base_url=BASE_URL) as tc:
        for _ in range(5):
            r = tc.post(
                "/api/v1/auth/login", json={"username": "admin", "password": "BadPassword!"}
            )
            assert r.status_code in (401, 429)
        # 6th attempt must be locked out (429) even with the right password.
        locked = tc.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PASS})
        assert locked.status_code == 429


def test_host_origin_body_limit_rate_limit_and_security_headers(
    web_home: Path,
) -> None:
    rt = WebRuntime(home=web_home)
    try:
        # Tight body limit (minimum valid is 4096) and tight rate limit.
        data = deepcopy(rt.config.data)
        data["web"]["max_request_body_bytes"] = 4096
        rt.config_manager.save_config_dict(data)
        rt.reload_config()

        app = create_app(runtime=rt, rate_limit_per_minute=10)
        with TestClient(app, base_url=BASE_URL) as tc:
            # Disallowed Host header rejected.
            assert (
                tc.get("/api/v1/status/health", headers={"Host": "evil.example.com"}).status_code
                == 400
            )
            assert (
                tc.get("/api/v1/status/health", headers={"Host": "testserver"}).status_code == 400
            )

            # Disallowed Origin / null Origin rejected on state-changing requests.
            assert (
                tc.post(
                    "/api/v1/auth/setup",
                    json={"username": "admin", "password": ADMIN_PASS},
                    headers={"Origin": "https://evil.example.com"},
                ).status_code
                == 403
            )
            assert (
                tc.post(
                    "/api/v1/auth/setup",
                    json={"username": "admin", "password": ADMIN_PASS},
                    headers={"Origin": "null"},
                ).status_code
                == 403
            )

            # Oversized body rejected with 413.
            assert (
                tc.post(
                    "/api/v1/auth/setup",
                    content=b"x" * 5000,
                    headers={"Content-Type": "application/json"},
                ).status_code
                == 413
            )

            # Security headers & no-store on API.
            ok = tc.get("/api/v1/status/health")
            assert ok.status_code == 200
            assert "script-src 'self'" in ok.headers.get("content-security-policy", "")
            assert ok.headers.get("x-content-type-options") == "nosniff"
            assert ok.headers.get("x-frame-options") == "DENY"
            assert "no-store" in ok.headers.get("cache-control", "")

            # Exhaust sliding-window rate limiter -> 429.
            statuses = [tc.get("/api/v1/status/health").status_code for _ in range(12)]
            assert 429 in statuses
    finally:
        rt.shutdown()


def test_openapi_docs_disabled_by_default_and_offline_behind_auth(
    web_home: Path,
) -> None:
    rt = WebRuntime(home=web_home)
    try:
        app = create_app(runtime=rt, rate_limit_per_minute=2000)
        with TestClient(app, base_url=BASE_URL) as tc:
            assert tc.get("/docs", follow_redirects=False).status_code in (302, 404)
            assert tc.get("/redoc", follow_redirects=False).status_code in (302, 404)
            assert tc.get("/openapi.json", follow_redirects=False).status_code in (302, 404)
            assert tc.get("/api/docs").status_code == 404
            assert tc.get("/api/openapi.json").status_code == 404

        data = deepcopy(rt.config.data)
        data["web"]["expose_docs"] = True
        rt.config_manager.save_config_dict(data)
        rt.reload_config()

        app2 = create_app(runtime=rt, rate_limit_per_minute=2000)
        with TestClient(app2, base_url=BASE_URL) as tc2:
            assert tc2.get("/api/docs").status_code == 401
            assert tc2.get("/api/openapi.json").status_code == 401
            tc2.post("/api/v1/auth/setup", json={"username": "admin", "password": ADMIN_PASS})
            doc_resp = tc2.get("/api/docs")
            assert doc_resp.status_code == 200
            assert "cdn.jsdelivr.net" not in doc_resp.text
            assert "unpkg.com" not in doc_resp.text
            schema = tc2.get("/api/openapi.json")
            assert schema.status_code == 200
            assert "/api/v1/status/health" in schema.json().get("paths", {})
    finally:
        rt.shutdown()


def test_path_traversal_symlink_escape_and_secret_redaction(
    authed: AuthedClient, tmp_path: Path
) -> None:
    c = authed.client
    outside = tmp_path / "secret_outside.txt"
    outside.write_text("TOP_SECRET_DATA", encoding="utf-8")
    outside_png = tmp_path / "secret.png"
    outside_png.write_bytes(b"\x89PNG\r\n\x1a\n")

    # Symlink placed inside repositories_dir and packages_dir pointing outside.
    repo_dir = authed.runtime.config.paths.repositories_dir / "2026-12-16" / "o_r_1"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "escape.png").symlink_to(outside_png)
    (repo_dir / "escape.txt").symlink_to(outside)
    (authed.runtime.config.paths.packages_dir / "escape.zip").symlink_to(outside)
    (authed.runtime.config.paths.backups_dir / "escape.tar.gz").symlink_to(outside)

    for url in (
        "/api/v1/screenshots/image?path=../../config/.env",
        "/api/v1/screenshots/image?path=2026-12-16/o_r_1/escape.png",
        "/api/v1/packages/file?path=../../config/.env",
        "/api/v1/packages/file?path=2026-12-16/o_r_1/escape.txt",
        "/api/v1/packages/download/escape.zip",
        "/api/v1/packages/download/..%2Fconfig%2F.env",
        "/api/v1/backups/download/escape.tar.gz",
        "/api/v1/backups/download/..%2Fconfig%2F.env",
        "/api/v1/docs/../../etc/passwd",
        "/api/v1/docs/NONEXISTENT",
    ):
        r = c.get(url)
        assert r.status_code in (400, 404), f"{url} -> {r.status_code}"
        assert "TOP_SECRET_DATA" not in r.text
        assert "ghp_SuperSecret" not in r.text

    # Stored secrets never leak in settings, telegram status, logs, or events.
    for url in ("/api/v1/settings", "/api/v1/telegram/status"):
        txt = c.get(url).text
        assert "ghp_SuperSecretTokenValue1234567890abcdef" not in txt
        assert "AAHSecretBotTokenValue1234567890abcd" not in txt

    # Log redaction and FluxEvents redaction.
    logging.getLogger("repoflux.test").warning(
        "leaked token ghp_SuperSecretTokenValue1234567890abcdef and bot 999888777:AAHSecretBotTokenValue1234567890abcd"
    )
    log_txt = c.get("/api/v1/logs").text
    assert "ghp_SuperSecretTokenValue1234567890abcdef" not in log_txt
    assert "AAHSecretBotTokenValue1234567890abcd" not in log_txt

    authed.runtime.events.emit(
        "system.alert",
        {"token": "ghp_SuperSecretTokenValue1234567890abcdef", "password": "secret-value"},
    )
    ev_txt = c.get("/api/v1/events/recent").text
    assert "ghp_SuperSecretTokenValue1234567890abcdef" not in ev_txt
    assert "secret-value" not in ev_txt
