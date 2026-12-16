"""Unit tests for the official GitHub REST API client."""

from __future__ import annotations

import time
from typing import Any

import pytest
import requests
from repoflux.database import Database
from repoflux.github_api import (
    GitHubAuthError,
    GitHubClient,
    GitHubNetworkError,
    GitHubRateLimitError,
)

from tests.conftest import FakeResponse, make_raw_github_repo


class FakeSession:
    def __init__(self, handler: Any) -> None:
        self.headers: dict[str, str] = {}
        self.calls: list[dict[str, Any]] = []
        self._handler = handler

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, "kwargs": kwargs})
        res = self._handler(url, kwargs)
        if isinstance(res, Exception):
            raise res
        return res

    def close(self) -> None:
        pass


def test_verify_authentication_classic_and_fine_grained(db: Database) -> None:
    def handler(url: str, _kw: dict[str, Any]) -> FakeResponse:
        if url.endswith("/rate_limit"):
            return FakeResponse(
                200,
                {
                    "resources": {
                        "core": {
                            "limit": 5000,
                            "remaining": 4990,
                            "reset": int(time.time()) + 3600,
                        },
                        "search": {"limit": 30, "remaining": 29, "reset": int(time.time()) + 60},
                    }
                },
            )
        if url.endswith("/user"):
            return FakeResponse(200, {"login": "dinesh"}, headers={"X-OAuth-Scopes": "public_repo"})
        return FakeResponse(404)

    client = GitHubClient(
        token="ghp_ValidToken12345678901234567890",
        db=db,
        session=FakeSession(handler),
        sleep_fn=lambda _: None,
    )  # type: ignore[arg-type]
    info = client.verify_authentication()
    assert info["authenticated"] is True
    assert info["login"] == "dinesh"
    assert info["core_limit"] == 5000
    assert info["scopes"] == ["public_repo"]
    # Rate limits persisted for dashboard.
    stored = db.get_state_json("github_rate_limits")
    assert stored["core"]["remaining"] == 4990


def test_verify_authentication_fine_grained_public_only(db: Database) -> None:
    def handler(url: str, _kw: dict[str, Any]) -> FakeResponse:
        if url.endswith("/rate_limit"):
            return FakeResponse(
                200,
                {
                    "resources": {
                        "core": {"limit": 5000, "remaining": 5000, "reset": 9999999999},
                        "search": {"limit": 30, "remaining": 30, "reset": 9999999999},
                    }
                },
            )
        return FakeResponse(403, {"message": "Resource not accessible by personal access token"})

    client = GitHubClient(
        token="github_pat_PublicOnly1234567890123456",
        db=db,
        session=FakeSession(handler),
        sleep_fn=lambda _: None,
    )  # type: ignore[arg-type]
    info = client.verify_authentication()
    assert info["authenticated"] is True
    assert info["token_type"] == "fine-grained-public"


def test_invalid_token_raises_auth_error() -> None:
    sess = FakeSession(lambda _u, _k: FakeResponse(401, {"message": "Bad credentials"}))
    client = GitHubClient(
        token="ghp_BadToken1234567890123456789012", session=sess, sleep_fn=lambda _: None
    )  # type: ignore[arg-type]
    with pytest.raises(GitHubAuthError):
        client.verify_authentication()


def test_search_pagination_stops_without_next_link(db: Database) -> None:
    def handler(_url: str, kw: dict[str, Any]) -> FakeResponse:
        page = kw["params"]["page"]
        if page == 1:
            return FakeResponse(
                200,
                {
                    "total_count": 4,
                    "items": [
                        make_raw_github_repo(1, name="r1"),
                        make_raw_github_repo(2, name="r2"),
                    ],
                },
                headers={"Link": '<https://api.github.com/search/repositories?page=2>; rel="next"'},
            )
        return FakeResponse(
            200,
            {
                "total_count": 4,
                "items": [make_raw_github_repo(3, name="r3"), make_raw_github_repo(4, name="r4")],
            },
            headers={"Link": '<https://api.github.com/search/repositories?page=1>; rel="prev"'},
        )

    sess = FakeSession(handler)
    client = GitHubClient(
        token="ghp_Token123456789012345678901234", db=db, session=sess, sleep_fn=lambda _: None
    )  # type: ignore[arg-type]
    items = client.search_repositories("is:public", per_page=2, max_pages=5)
    assert [i["id"] for i in items] == [1, 2, 3, 4]
    assert len(sess.calls) == 2


def test_conditional_etag_cache_and_304(db: Database) -> None:
    calls = 0

    def handler(_url: str, kw: dict[str, Any]) -> FakeResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return FakeResponse(200, {"id": 42, "name": "cached"}, headers={"ETag": '"abc123"'})
        assert kw["headers"].get("If-None-Match") == '"abc123"'
        return FakeResponse(304, headers={"ETag": '"abc123"'})

    client = GitHubClient(
        db=db, cache_ttl_seconds=60, session=FakeSession(handler), sleep_fn=lambda _: None
    )  # type: ignore[arg-type]
    first, _ = client.request_json("/repos/alice/cached")
    assert first["id"] == 42
    # Fresh hit avoids network completely.
    second, hdrs = client.request_json("/repos/alice/cached")
    assert second["id"] == 42
    assert hdrs.get("X-RepoFlux-Cache") == "HIT"
    assert calls == 1

    # Expire cache row to force conditional 304 request.
    with db.transaction() as conn:
        conn.execute("UPDATE http_cache SET expires_at = '2000-01-01T00:00:00Z'")
    third, _ = client.request_json("/repos/alice/cached")
    assert third["id"] == 42
    assert calls == 2


def test_rate_limit_wait_and_exceeded() -> None:
    slept: list[float] = []
    attempts = 0

    def short_limit(_u: str, _k: dict[str, Any]) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return FakeResponse(
                429, {"message": "secondary rate limit"}, headers={"Retry-After": "2"}
            )
        return FakeResponse(200, {"ok": True})

    client = GitHubClient(
        session=FakeSession(short_limit), max_rate_limit_wait_seconds=10, sleep_fn=slept.append
    )  # type: ignore[arg-type]
    data, _ = client.request_json("/rate_limit", use_cache=False)
    assert data == {"ok": True}
    assert slept == [2]

    def long_limit(_u: str, _k: dict[str, Any]) -> FakeResponse:
        return FakeResponse(
            403,
            {"message": "API rate limit exceeded"},
            headers={
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(time.time()) + 3600),
            },
        )

    client2 = GitHubClient(
        session=FakeSession(long_limit), max_rate_limit_wait_seconds=5, sleep_fn=lambda _: None
    )  # type: ignore[arg-type]
    with pytest.raises(GitHubRateLimitError):
        client2.request_json("/rate_limit", use_cache=False)


def test_network_retry_and_exhaustion() -> None:
    sess = FakeSession(lambda _u, _k: requests.exceptions.ConnectTimeout("timeout"))
    client = GitHubClient(session=sess, max_retries=2, sleep_fn=lambda _: None)  # type: ignore[arg-type]
    with pytest.raises(GitHubNetworkError):
        client.request_json("/repos/a/b", use_cache=False)
    assert len(sess.calls) == 3
