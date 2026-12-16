"""Official GitHub REST API client with caching, pagination, and rate-limit handling."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import requests

from repoflux import GITHUB_REPO_URL, get_version
from repoflux.database import Database
from repoflux.logger import get_logger
from repoflux.security import GLOBAL_REDACTOR, redact_text
from repoflux.utils import backoff_delay, parse_iso, utc_now

log = get_logger("github_api")

GITHUB_API_VERSION = "2022-11-28"
GITHUB_SEARCH_MAX_RESULTS = 1000


class GitHubAPIError(RuntimeError):
    """Base error raised for GitHub API failures."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(redact_text(message))
        self.status_code = status_code


class GitHubAuthError(GitHubAPIError):
    """Raised when a GitHub personal access token is invalid or rejected."""


class GitHubRateLimitError(GitHubAPIError):
    """Raised when primary or secondary GitHub API rate limits are exceeded."""

    def __init__(
        self,
        message: str,
        *,
        resource: str = "core",
        reset_at: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message, status_code=403)
        self.resource = resource
        self.reset_at = reset_at
        self.retry_after = retry_after


class GitHubNetworkError(GitHubAPIError):
    """Raised on transient network/DNS/timeout failures after retries."""


@dataclass
class RateLimitInfo:
    """Snapshot of GitHub REST API rate-limit headers for one resource."""

    resource: str
    limit: int
    remaining: int
    reset: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource": self.resource,
            "limit": self.limit,
            "remaining": self.remaining,
            "reset": self.reset,
        }


class GitHubClient:
    """Lightweight, reusable GitHub REST API v3 client."""

    def __init__(
        self,
        *,
        token: str = "",
        base_url: str = "https://api.github.com",
        db: Database | None = None,
        timeout_seconds: int = 30,
        cache_ttl_seconds: int = 1800,
        max_rate_limit_wait_seconds: int = 65,
        max_retries: int = 3,
        session: requests.Session | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.token = token.strip()
        if self.token:
            GLOBAL_REDACTOR.register(self.token)
        self.base_url = base_url.rstrip("/")
        self.db = db
        self.timeout_seconds = int(timeout_seconds)
        self.cache_ttl_seconds = int(cache_ttl_seconds)
        self.max_rate_limit_wait_seconds = int(max_rate_limit_wait_seconds)
        self.max_retries = int(max_retries)
        self._sleep = sleep_fn
        self._owns_session = session is None
        self.session = session or requests.Session()
        if self._owns_session:
            from requests.adapters import HTTPAdapter

            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
            self.session.mount("https://", adapter)
        self.token_expiration: str | None = None
        self.session.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": GITHUB_API_VERSION,
                "User-Agent": f"RepoFlux/{get_version()} (+{GITHUB_REPO_URL})",
            }
        )
        if self.token:
            self.session.headers["Authorization"] = f"Bearer {self.token}"
        self.rate_limits: dict[str, RateLimitInfo] = {}
        self._last_search_ts: float = 0.0

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    @property
    def authenticated(self) -> bool:
        return bool(self.token)

    def _cache_key(self, path: str, params: dict[str, Any] | None) -> str:
        qs = urlencode(sorted((params or {}).items()), doseq=True)
        raw = f"{self.base_url}{path}?{qs}|auth={int(self.authenticated)}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _update_rate_limits(self, headers: Any, fallback_resource: str = "core") -> None:
        try:
            limit = headers.get("X-RateLimit-Limit")
            remaining = headers.get("X-RateLimit-Remaining")
            reset = headers.get("X-RateLimit-Reset")
            if limit is None or remaining is None or reset is None:
                return
            resource = str(headers.get("X-RateLimit-Resource", fallback_resource)).lower()
            info = RateLimitInfo(
                resource=resource,
                limit=int(limit),
                remaining=int(remaining),
                reset=int(reset),
            )
            self.rate_limits[resource] = info
            exp = headers.get("github-authentication-token-expiration")
            if exp:
                self.token_expiration = str(exp).strip()
            if self.db is not None:
                snapshot = {k: v.to_dict() for k, v in self.rate_limits.items()}
                self.db.set_state("github_rate_limits", snapshot)
        except (TypeError, ValueError):
            pass

    def _pace_search(self) -> None:
        min_gap = 2.1 if self.authenticated else 6.2
        elapsed = time.monotonic() - self._last_search_ts
        if self._last_search_ts > 0 and elapsed < min_gap:
            self._sleep(min_gap - elapsed)
        self._last_search_ts = time.monotonic()

    def request_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        use_cache: bool = True,
        allow_404: bool = False,
        resource: str = "core",
    ) -> tuple[Any, dict[str, str]]:
        """Execute a verified HTTPS GET request with conditional caching and retries."""
        url = path if path.startswith("https://") else f"{self.base_url}/{path.lstrip('/')}"
        cache_entry: dict[str, Any] | None = None
        cache_key = ""
        headers: dict[str, str] = {}

        if use_cache and self.db is not None and self.cache_ttl_seconds > 0:
            cache_key = self._cache_key(path, params)
            cache_entry = self.db.get_http_cache(cache_key)
            if cache_entry is not None:
                expires = parse_iso(cache_entry.get("expires_at"))
                if expires is not None and expires > utc_now():
                    try:
                        return json.loads(cache_entry["response_json"]), {"X-RepoFlux-Cache": "HIT"}
                    except json.JSONDecodeError:
                        cache_entry = None
                if cache_entry is not None:
                    if cache_entry.get("etag"):
                        headers["If-None-Match"] = cache_entry["etag"]
                    if cache_entry.get("last_modified"):
                        headers["If-Modified-Since"] = cache_entry["last_modified"]

        attempt = 0
        while True:
            attempt += 1
            if resource == "search":
                self._pace_search()
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=(min(10, self.timeout_seconds), self.timeout_seconds),
                    verify=True,
                )
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                if attempt <= self.max_retries:
                    delay = backoff_delay(attempt, base=2.0, max_delay=60.0)
                    log.warning(
                        "GitHub request network error (attempt %d/%d), retrying in %.1fs: %s",
                        attempt,
                        self.max_retries + 1,
                        delay,
                        redact_text(str(exc)),
                    )
                    self._sleep(delay)
                    continue
                raise GitHubNetworkError(f"GitHub network error for {path}: {exc}") from exc
            except requests.exceptions.RequestException as exc:
                raise GitHubAPIError(f"GitHub request failed for {path}: {exc}") from exc

            self._update_rate_limits(resp.headers, fallback_resource=resource)

            if resp.status_code == 304 and cache_entry is not None:
                if self.db is not None and cache_key:
                    self.db.set_http_cache(
                        cache_key,
                        response_json=cache_entry["response_json"],
                        etag=resp.headers.get("ETag") or cache_entry.get("etag"),
                        last_modified=resp.headers.get("Last-Modified")
                        or cache_entry.get("last_modified"),
                        ttl_seconds=self.cache_ttl_seconds,
                    )
                return json.loads(cache_entry["response_json"]), dict(resp.headers)

            if resp.status_code == 200:
                try:
                    payload = resp.json()
                except ValueError as exc:
                    raise GitHubAPIError(f"Invalid JSON from GitHub API ({path}): {exc}") from exc
                if use_cache and self.db is not None and cache_key and self.cache_ttl_seconds > 0:
                    self.db.set_http_cache(
                        cache_key,
                        response_json=json.dumps(payload, ensure_ascii=False),
                        etag=resp.headers.get("ETag"),
                        last_modified=resp.headers.get("Last-Modified"),
                        ttl_seconds=self.cache_ttl_seconds,
                    )
                return payload, dict(resp.headers)

            if resp.status_code == 404 and allow_404:
                return None, dict(resp.headers)

            if resp.status_code == 401:
                raise GitHubAuthError(
                    "GitHub authentication failed (HTTP 401). Verify GITHUB_TOKEN.",
                    status_code=401,
                )

            if resp.status_code in {403, 429}:
                body_text = (resp.text or "").lower()
                retry_after_raw = resp.headers.get("Retry-After")
                remaining_raw = resp.headers.get("X-RateLimit-Remaining")
                reset_raw = resp.headers.get("X-RateLimit-Reset")
                is_rate_limit = (
                    resp.status_code == 429
                    or remaining_raw == "0"
                    or "rate limit" in body_text
                    or "abuse detection" in body_text
                    or retry_after_raw is not None
                )
                if is_rate_limit:
                    wait_seconds = 60
                    retry_after = (
                        int(retry_after_raw)
                        if retry_after_raw and retry_after_raw.isdigit()
                        else None
                    )
                    reset_at = int(reset_raw) if reset_raw and reset_raw.isdigit() else None
                    if retry_after is not None:
                        wait_seconds = max(1, retry_after)
                    elif reset_at is not None:
                        wait_seconds = max(1, int(reset_at - time.time()) + 1)
                    if (
                        wait_seconds <= self.max_rate_limit_wait_seconds
                        and attempt <= self.max_retries
                    ):
                        log.warning(
                            "GitHub %s rate limit reached; sleeping %ds before retry.",
                            resource,
                            wait_seconds,
                        )
                        self._sleep(wait_seconds)
                        continue
                    raise GitHubRateLimitError(
                        f"GitHub {resource} rate limit exceeded (wait ~{wait_seconds}s).",
                        resource=resource,
                        reset_at=reset_at,
                        retry_after=retry_after,
                    )
                raise GitHubAPIError(
                    f"GitHub API forbidden (HTTP 403) for {path}.",
                    status_code=403,
                )

            if resp.status_code == 422:
                raise GitHubAPIError(
                    f"GitHub API rejected query (HTTP 422) for {path}: {resp.text[:240]}",
                    status_code=422,
                )

            if resp.status_code >= 500 and attempt <= self.max_retries:
                delay = backoff_delay(attempt, base=2.0, max_delay=60.0)
                log.warning(
                    "GitHub server error HTTP %d for %s; retrying in %.1fs.",
                    resp.status_code,
                    path,
                    delay,
                )
                self._sleep(delay)
                continue

            raise GitHubAPIError(
                f"GitHub API HTTP {resp.status_code} for {path}: {resp.text[:240]}",
                status_code=resp.status_code,
            )

    def get_rate_limit(self) -> dict[str, Any]:
        """Fetch live GitHub API rate-limit status without caching."""
        payload, _ = self.request_json("/rate_limit", use_cache=False, resource="core")
        resources = payload.get("resources", {})
        for res_name in ("core", "search"):
            data = resources.get(res_name)
            if isinstance(data, dict):
                self.rate_limits[res_name] = RateLimitInfo(
                    resource=res_name,
                    limit=int(data.get("limit", 0)),
                    remaining=int(data.get("remaining", 0)),
                    reset=int(data.get("reset", 0)),
                )
        if self.db is not None and self.rate_limits:
            self.db.set_state(
                "github_rate_limits",
                {k: v.to_dict() for k, v in self.rate_limits.items()},
            )
        return payload

    def verify_authentication(self) -> dict[str, Any]:
        """Validate GitHub connectivity and optional token authentication.

        Supports both classic PATs and fine-grained public-repo read-only PATs.
        """
        rl = self.get_rate_limit()
        core = rl.get("resources", {}).get("core", {})
        search = rl.get("resources", {}).get("search", {})
        result: dict[str, Any] = {
            "authenticated": False,
            "login": None,
            "token_type": "none" if not self.token else "fine-grained-or-classic",
            "core_limit": int(core.get("limit", 0)),
            "core_remaining": int(core.get("remaining", 0)),
            "core_reset": int(core.get("reset", 0)),
            "search_limit": int(search.get("limit", 0)),
            "search_remaining": int(search.get("remaining", 0)),
            "search_reset": int(search.get("reset", 0)),
            "scopes": [],
            "token_expiration": self.token_expiration,
        }
        if not self.token:
            return result
        try:
            user_data, headers = self.request_json("/user", use_cache=False, resource="core")
            result["authenticated"] = True
            result["login"] = user_data.get("login")
            scopes = headers.get("X-OAuth-Scopes", "")
            result["scopes"] = [s.strip() for s in scopes.split(",") if s.strip()]
            result["token_expiration"] = (
                headers.get("github-authentication-token-expiration") or self.token_expiration
            )
            result["token_type"] = (
                "fine-grained" if self.token.startswith("github_pat_") else "classic"
            )
        except GitHubAPIError as exc:
            if exc.status_code == 403 and result["core_limit"] >= 1000:
                # Fine-grained public-only tokens can authenticate without /user read scope.
                result["authenticated"] = True
                result["token_type"] = "fine-grained-public"  # noqa: S105  # nosec B105
            else:
                raise
        return result

    def search_repositories(
        self,
        query: str,
        *,
        sort: str = "stars",
        order: str = "desc",
        per_page: int = 30,
        max_pages: int = 2,
    ) -> list[dict[str, Any]]:
        """Search public GitHub repositories respecting pagination and the 1000-item cap."""
        per_page = max(1, min(100, int(per_page)))
        max_pages = max(1, min(10, int(max_pages)))
        items: list[dict[str, Any]] = []

        for page in range(1, max_pages + 1):
            if (page - 1) * per_page >= GITHUB_SEARCH_MAX_RESULTS:
                break
            params = {
                "q": query,
                "sort": sort,
                "order": order,
                "per_page": per_page,
                "page": page,
            }
            payload, headers = self.request_json(
                "/search/repositories",
                params=params,
                use_cache=True,
                resource="search",
            )
            batch = payload.get("items", []) if isinstance(payload, dict) else []
            if not isinstance(batch, list):
                break
            items.extend(batch)
            total_count = int(payload.get("total_count", len(items)))
            if len(batch) < per_page:
                break
            if len(items) >= min(total_count, GITHUB_SEARCH_MAX_RESULTS):
                break
            link = headers.get("Link", "")
            if link and 'rel="next"' not in link:
                break
        return items

    def get_repository(self, owner: str, repo: str) -> dict[str, Any] | None:
        """Fetch metadata for a single public repository."""
        payload, _ = self.request_json(
            f"/repos/{owner}/{repo}",
            use_cache=True,
            allow_404=True,
            resource="core",
        )
        return payload if isinstance(payload, dict) else None

    def get_latest_release(self, owner: str, repo: str) -> dict[str, Any] | None:
        """Fetch the latest published non-draft release for a repository."""
        payload, _ = self.request_json(
            f"/repos/{owner}/{repo}/releases/latest",
            use_cache=True,
            allow_404=True,
            resource="core",
        )
        return payload if isinstance(payload, dict) else None

    def has_readme(self, owner: str, repo: str) -> bool | None:
        """Return whether *owner/repo* exposes a public README via the GitHub API."""
        try:
            payload, _ = self.request_json(
                f"/repos/{owner}/{repo}/readme",
                use_cache=True,
                allow_404=True,
                resource="core",
            )
            return bool(isinstance(payload, dict) and payload.get("name"))
        except GitHubAPIError:
            return None

    def get_contributors_count(self, owner: str, repo: str) -> int | None:
        """Estimate contributor count using ``per_page=1`` + ``Link: rel=last`` pagination header."""
        import re

        try:
            payload, headers = self.request_json(
                f"/repos/{owner}/{repo}/contributors",
                params={"per_page": 1, "anon": "false"},
                use_cache=True,
                allow_404=True,
                resource="core",
            )
            if not isinstance(payload, list) or not payload:
                return 0
            link = headers.get("Link", "")
            m = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link)
            if m:
                return int(m.group(1))
            return len(payload)
        except GitHubAPIError:
            return None

    def list_user_repos(self, username: str, *, per_page: int = 20) -> list[dict[str, Any]]:
        """List recent public repositories owned by *username*."""
        payload, _ = self.request_json(
            f"/users/{username}/repos",
            params={
                "type": "owner",
                "sort": "created",
                "direction": "desc",
                "per_page": max(1, min(100, int(per_page))),
            },
            use_cache=True,
            allow_404=True,
            resource="core",
        )
        return payload if isinstance(payload, list) else []

    def list_org_repos(self, org: str, *, per_page: int = 20) -> list[dict[str, Any]]:
        """List recent public repositories belonging to *org*."""
        payload, _ = self.request_json(
            f"/orgs/{org}/repos",
            params={
                "type": "public",
                "sort": "created",
                "direction": "desc",
                "per_page": max(1, min(100, int(per_page))),
            },
            use_cache=True,
            allow_404=True,
            resource="core",
        )
        return payload if isinstance(payload, list) else []

    def list_releases(self, owner: str, repo: str, *, per_page: int = 10) -> list[dict[str, Any]]:
        """List recent GitHub releases for a repository."""
        payload, _ = self.request_json(
            f"/repos/{owner}/{repo}/releases",
            params={"per_page": max(1, min(100, int(per_page)))},
            use_cache=False,
            allow_404=True,
            resource="core",
        )
        return payload if isinstance(payload, list) else []
