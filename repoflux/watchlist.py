"""Developer, organization, repository, topic, and keyword watchlists.

Monitors public GitHub events separately from general repository discovery.
Does not resend previously delivered repositories by default; repeat release
notifications are strictly opt-in (``notify_releases=True``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.discovery import normalize_github_repo
from repoflux.github_api import GitHubAPIError, GitHubClient, GitHubRateLimitError
from repoflux.logger import get_logger
from repoflux.security import validate_github_repo_slug
from repoflux.utils import utc_now_iso

log = get_logger("watchlist")

VALID_WATCHLIST_TYPES = frozenset({"developer", "organization", "repository", "topic", "keyword"})

_TYPE_ALIASES = {
    "dev": "developer",
    "user": "developer",
    "owner": "developer",
    "developer": "developer",
    "org": "organization",
    "organization": "organization",
    "repo": "repository",
    "repository": "repository",
    "topic": "topic",
    "keyword": "keyword",
    "kw": "keyword",
    "search": "keyword",
}


class WatchlistError(ValueError):
    """Raised when a watchlist target or type is invalid."""


def normalize_watchlist_entry(entry_type: str, target: str) -> tuple[str, str]:
    """Normalize and validate a watchlist ``(entry_type, target)`` pair."""
    etype = _TYPE_ALIASES.get(str(entry_type or "").strip().lower())
    if not etype:
        raise WatchlistError(
            f"Unsupported watchlist type {entry_type!r}. "
            f"Choose from: {', '.join(sorted(VALID_WATCHLIST_TYPES))}."
        )
    raw = str(target or "").strip().lstrip("@")
    if not raw or len(raw) > 120:
        raise WatchlistError("Watchlist target must be 1-120 characters.")
    if etype == "repository":
        raw = raw.removeprefix("https://github.com/").removesuffix(".git").strip("/")
        owner, repo = validate_github_repo_slug(raw)
        return etype, f"{owner}/{repo}"
    if etype in {"developer", "organization"}:
        owner, _ = validate_github_repo_slug(f"{raw}/placeholder")
        return etype, owner
    if etype == "topic":
        cleaned = raw.lower().lstrip("#")
        if not cleaned.replace("-", "").isalnum():
            raise WatchlistError(f"Invalid GitHub topic: {target!r}")
        return etype, cleaned
    return etype, raw


@dataclass
class WatchlistScanSummary:
    """Summary of one watchlist monitoring sweep."""

    entries_checked: int = 0
    events_detected: int = 0
    events_new: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    rate_limited: bool = False


class WatchlistManager:
    """Manages CRUD and public event scanning for GitHub watchlists."""

    def __init__(
        self,
        config: RepoFluxConfig,
        db: Database,
        github: GitHubClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self._github_override = github

    def add(
        self,
        entry_type: str,
        target: str,
        *,
        notify_new_repos: bool = True,
        notify_releases: bool = False,
        notify_star_growth: bool = True,
        notify_updates: bool = False,
        star_growth_threshold: int | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        etype, norm_target = normalize_watchlist_entry(entry_type, target)
        threshold = (
            int(star_growth_threshold)
            if star_growth_threshold is not None
            else int(self.config.watchlist.get("default_star_growth_threshold", 50))
        )
        return self.db.add_watchlist_entry(
            etype,
            norm_target,
            notify_new_repos=notify_new_repos,
            notify_releases=notify_releases,
            notify_star_growth=notify_star_growth,
            notify_updates=notify_updates,
            star_growth_threshold=max(1, threshold),
            notes=notes,
        )

    def remove(self, entry_type: str, target: str) -> bool:
        etype, norm_target = normalize_watchlist_entry(entry_type, target)
        return self.db.remove_watchlist_entry(etype, norm_target)

    def remove_by_id(self, watchlist_id: int) -> bool:
        return self.db.remove_watchlist_by_id(int(watchlist_id))

    def list_entries(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        return self.db.list_watchlist(enabled_only=enabled_only)

    def list_events(
        self, *, unnotified_only: bool = False, limit: int = 50
    ) -> list[dict[str, Any]]:
        return self.db.list_watchlist_events(unnotified_only=unnotified_only, limit=limit)

    def scan(self, *, dry_run: bool = False) -> WatchlistScanSummary:
        """Poll all enabled watchlist targets and record new public events."""
        summary = WatchlistScanSummary()
        entries = self.list_entries(enabled_only=True)
        if not entries:
            return summary

        owns_gh = self._github_override is None
        gh = self._github_override or GitHubClient(
            token=self.config.active_github_token(),
            base_url=self.config.github["api_base_url"],
            db=self.db,
            timeout_seconds=int(self.config.github["timeout_seconds"]),
            cache_ttl_seconds=int(self.config.github["cache_ttl_seconds"]),
            max_rate_limit_wait_seconds=int(self.config.github["max_rate_limit_wait_seconds"]),
            max_retries=int(self.config.github["max_retries"]),
        )
        max_events = int(self.config.watchlist.get("max_events_per_scan", 25))
        try:
            for entry in entries:
                if len(summary.events) >= max_events:
                    break
                try:
                    raw_repos = self._fetch_repos_for_entry(gh, entry)
                    summary.entries_checked += 1
                except GitHubRateLimitError as exc:
                    summary.rate_limited = True
                    summary.errors.append(str(exc))
                    break
                except GitHubAPIError as exc:
                    summary.errors.append(f"{entry['entry_type']}:{entry['target']}: {exc}")
                    continue

                is_first_check = not bool(entry.get("last_checked_at"))
                for raw in raw_repos[:20]:
                    repo = normalize_github_repo(raw)
                    if repo is None:
                        continue
                    gid = repo["github_id"]
                    existing = self.db.get_repository(gid)
                    prior_obs = self.db.get_latest_observation(gid)
                    already_delivered = self.db.is_duplicate_handled(gid)

                    rel_tag = repo.get("latest_release_tag")
                    if bool(entry.get("notify_releases")) and not summary.rate_limited:
                        try:
                            rel = gh.get_latest_release(repo["owner"], repo["name"])
                            if rel and rel.get("tag_name"):
                                rel_tag = str(rel["tag_name"])
                                repo["latest_release_tag"] = rel_tag
                                repo["latest_release_at"] = rel.get("published_at") or rel.get(
                                    "created_at"
                                )
                        except GitHubRateLimitError:
                            summary.rate_limited = True
                        except GitHubAPIError:
                            pass

                    if not dry_run:
                        self.db.upsert_repository(
                            repo,
                            category=f"watchlist:{entry['entry_type']}",
                            categories=[f"watchlist:{entry['entry_type']}"],
                            discovery_mode="watchlist",
                        )
                        self.db.record_observation(
                            gid,
                            stars=repo["stars"],
                            forks=repo["forks"],
                            open_issues=repo["open_issues"],
                            watchers=repo["watchers"],
                            pushed_at=repo.get("repo_pushed_at"),
                            latest_release_tag=rel_tag,
                        )

                    detected: list[tuple[str, str, str]] = []
                    # 1. Newly created / newly observed repo (skip delivered by default).
                    if (
                        bool(entry.get("notify_new_repos", 1))
                        and existing is None
                        and not already_delivered
                        and not is_first_check
                    ):
                        detected.append(
                            (
                                "new_repository",
                                f"new:{entry['id']}:{gid}",
                                f"New repo {repo['full_name']} ({repo['stars']} stars) matched watchlist {entry['entry_type']}:{entry['target']}",
                            )
                        )

                    # 2. New release (explicit opt-in for repeat notifications).
                    if bool(entry.get("notify_releases", 0)) and rel_tag:
                        prev_tag = existing.get("latest_release_tag") if existing else None
                        if prev_tag != rel_tag and (not already_delivered or prev_tag is not None):
                            detected.append(
                                (
                                    "new_release",
                                    f"rel:{entry['id']}:{gid}:{rel_tag}",
                                    f"New release {rel_tag} for {repo['full_name']}",
                                )
                            )

                    # 3. Significant observed star growth (strictly from stored observation).
                    if bool(entry.get("notify_star_growth", 1)) and prior_obs is not None:
                        delta = int(repo["stars"]) - int(prior_obs.get("stars", 0))
                        thresh = int(entry.get("star_growth_threshold", 50))
                        if delta >= thresh and not already_delivered:
                            bucket = int(repo["stars"]) // max(1, thresh)
                            detected.append(
                                (
                                    "star_growth",
                                    f"stars:{entry['id']}:{gid}:{bucket}",
                                    f"{repo['full_name']} gained +{delta} observed stars (now {repo['stars']})",
                                )
                            )

                    # 4. Repository update (push timestamp advanced).
                    if (
                        bool(entry.get("notify_updates", 0))
                        and existing is not None
                        and repo.get("repo_pushed_at")
                        and existing.get("repo_pushed_at") != repo.get("repo_pushed_at")
                        and not already_delivered
                    ):
                        detected.append(
                            (
                                "repository_update",
                                f"upd:{entry['id']}:{gid}:{repo['repo_pushed_at']}",
                                f"{repo['full_name']} pushed updates at {repo['repo_pushed_at']}",
                            )
                        )

                    for ev_type, ev_key, ev_summary in detected:
                        if len(summary.events) >= max_events:
                            break
                        summary.events_detected += 1
                        ev_dict = {
                            "watchlist_id": int(entry["id"]),
                            "github_id": gid,
                            "full_name": repo["full_name"],
                            "url": repo["url"],
                            "event_type": ev_type,
                            "event_key": ev_key,
                            "summary": ev_summary,
                            "detected_at": utc_now_iso(),
                        }
                        if dry_run:
                            summary.events_new += 1
                            summary.events.append(ev_dict)
                        else:
                            inserted = self.db.record_watchlist_event(
                                watchlist_id=int(entry["id"]),
                                github_id=gid,
                                full_name=repo["full_name"],
                                url=repo["url"],
                                event_type=ev_type,
                                event_key=ev_key,
                                summary=ev_summary,
                            )
                            if inserted:
                                summary.events_new += 1
                                summary.events.append(ev_dict)

                if not dry_run:
                    self.db.touch_watchlist_checked(int(entry["id"]))
        finally:
            if owns_gh:
                gh.close()
        return summary

    @staticmethod
    def _fetch_repos_for_entry(gh: GitHubClient, entry: dict[str, Any]) -> list[dict[str, Any]]:
        etype = entry["entry_type"]
        target = entry["target"]
        if etype == "repository":
            owner, name = target.split("/", 1)
            item = gh.get_repository(owner, name)
            return [item] if item else []
        if etype == "developer":
            if hasattr(gh, "list_user_repos"):
                return gh.list_user_repos(target, per_page=20)
            return gh.search_repositories(
                f"is:public user:{target}", sort="updated", per_page=20, max_pages=1
            )
        if etype == "organization":
            if hasattr(gh, "list_org_repos"):
                return gh.list_org_repos(target, per_page=20)
            return gh.search_repositories(
                f"is:public org:{target}", sort="updated", per_page=20, max_pages=1
            )
        if etype == "topic":
            return gh.search_repositories(
                f"is:public topic:{target}", sort="updated", per_page=20, max_pages=1
            )
        if etype == "keyword":
            quoted = f'"{target}"' if " " in target else target
            return gh.search_repositories(
                f"is:public {quoted} in:name,description", sort="updated", per_page=20, max_pages=1
            )
        return []
