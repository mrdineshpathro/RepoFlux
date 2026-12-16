"""Tests for multi-mode repository discovery, categories, filtering, and deduplication."""

from __future__ import annotations

from typing import Any

from repoflux.categories import DEFAULT_CATEGORIES
from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.discovery import DiscoveryEngine

from tests.conftest import make_raw_github_repo


class StubGitHub:
    def __init__(
        self, items: list[dict[str, Any]], releases: dict[str, dict[str, Any]] | None = None
    ) -> None:
        self.authenticated = True
        self._items = items
        self._releases = releases or {}
        self.queries: list[str] = []

    def search_repositories(self, query: str, **_kw: Any) -> list[dict[str, Any]]:
        self.queries.append(query)
        return list(self._items)

    def get_latest_release(self, owner: str, repo: str) -> dict[str, Any] | None:
        return self._releases.get(f"{owner}/{repo}")


def test_default_categories_cover_all_sixteen() -> None:
    assert len(DEFAULT_CATEGORIES) == 17
    enabled_ids = {c["id"] for c in DEFAULT_CATEGORIES if c.get("enabled", True)}
    disabled_ids = {c["id"] for c in DEFAULT_CATEGORIES if not c.get("enabled", True)}
    assert disabled_ids == {"ai-tools"}
    assert {
        "ethical-hacking",
        "penetration-testing",
        "bug-bounty",
        "cybersecurity",
        "osint",
        "digital-forensics",
        "defensive-security",
        "network-security",
        "web-application-security",
        "mobile-application-security",
        "cloud-security",
        "security-automation",
        "developer-tools",
        "trending-open-source",
        "newly-released",
        "potentially-viral",
    } == enabled_ids


def test_build_queries_includes_all_nine_modes(config: RepoFluxConfig, db: Database) -> None:
    gh = StubGitHub([])
    engine = DiscoveryEngine(config, db, gh)  # type: ignore[arg-type]
    cats = config.categories_registry.load_enabled()
    plan = engine.build_queries(cats)
    modes = {m for m, _, _, _ in plan}
    assert {
        "daily_trending",
        "weekly_trending",
        "monthly_trending",
        "recently_created",
        "recently_updated",
        "fast_growing",
        "most_starred",
        "newly_released",
        "category",
    }.issubset(modes)
    assert {"hidden_gems", "high_potential", "popular_cybersecurity", "osint_repos"}.issubset(modes)


def test_discovery_filters_invalid_and_deduplicates(config: RepoFluxConfig, db: Database) -> None:
    config.discovery["modes"] = ["daily_trending", "category"]
    config.discovery["minimum_stars"] = 50
    items = [
        make_raw_github_repo(1, name="valid-osint", stars=120, topics=["osint", "cybersecurity"]),
        make_raw_github_repo(2, name="a-fork", stars=500, fork=True),
        make_raw_github_repo(3, name="archived-repo", stars=500, archived=True),
        make_raw_github_repo(4, name="disabled-repo", stars=500, disabled=True),
        make_raw_github_repo(5, name="empty-repo", stars=500, size=0),
        make_raw_github_repo(6, name="low-stars", stars=12),
        make_raw_github_repo(7, name="private-repo", stars=900, private=True),
        {
            **make_raw_github_repo(8, name="evil-url", stars=900),
            "html_url": "https://evil.example/a/b",
        },
    ]
    gh = StubGitHub(
        items,
        releases={
            "alice/valid-osint": {"tag_name": "v0.2.0", "published_at": "2026-12-15T00:00:00Z"}
        },
    )
    engine = DiscoveryEngine(config, db, gh)  # type: ignore[arg-type]
    cats = [c for c in config.categories_registry.load() if c.id == "osint"]
    summary = engine.discover(max_repositories=5, categories=cats)

    assert summary.unique_candidates == 1
    assert len(summary.selected) == 1
    sel = summary.selected[0]
    assert sel.repo["github_id"] == 1
    assert sel.repo["latest_release_tag"] == "v0.2.0"

    # Mark selected/delivered, then rename the repo and re-discover -> must skip duplicate by github_id.
    db.select_and_enqueue_screenshot(1)
    renamed = make_raw_github_repo(
        1, owner="bob", name="renamed-osint", stars=180, topics=["osint"]
    )
    gh2 = StubGitHub([renamed])
    summary2 = DiscoveryEngine(config, db, gh2).discover(max_repositories=5, categories=cats)  # type: ignore[arg-type]
    assert summary2.duplicates_skipped == 1
    assert summary2.selected == []
    assert summary2.renamed_detected == 1
    aliases = db.get_aliases(1)
    assert len(aliases) == 2


def test_discovery_fork_filter_configurable_and_language_filter(
    config: RepoFluxConfig, db: Database
) -> None:
    config.discovery["modes"] = ["daily_trending"]
    config.discovery["exclude_forks"] = False
    config.discovery["languages"] = ["Rust"]
    items = [
        make_raw_github_repo(10, name="rust-fork", stars=100, language="Rust", fork=True),
        make_raw_github_repo(11, name="py-repo", stars=100, language="Python", fork=False),
    ]
    summary = DiscoveryEngine(config, db, StubGitHub(items)).discover(categories=[])  # type: ignore[arg-type]
    assert [c.repo["github_id"] for c in summary.selected] == [10]
