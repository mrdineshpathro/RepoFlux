"""Multi-mode public GitHub repository discovery engine.

Only inspects public GitHub repository metadata via the official REST API.
Never clones, installs, or executes discovered software.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from repoflux.categories import Category
from repoflux.config import RepoFluxConfig
from repoflux.database import Database
from repoflux.github_api import GitHubAPIError, GitHubClient, GitHubRateLimitError
from repoflux.hidden_gems import build_hidden_gem_queries, evaluate_hidden_gem
from repoflux.logger import get_logger
from repoflux.quality_filter import QualityFilter
from repoflux.ranking import RankingEngine, RankingResult
from repoflux.security import SecurityError, validate_github_repo_url
from repoflux.utils import parse_iso, utc_now

log = get_logger("discovery")

_WINDOW_HOURS: dict[str, int] = {
    "6h": 6,
    "12h": 12,
    "24h": 24,
    "48h": 48,
    "7d": 7 * 24,
    "30d": 30 * 24,
}


@dataclass
class DiscoveryCandidate:
    """Normalized candidate repository accumulated across discovery queries."""

    repo: dict[str, Any]
    matched_categories: dict[str, Category] = field(default_factory=dict)
    modes: set[str] = field(default_factory=set)
    prior_observation: dict[str, Any] | None = None
    observations: list[dict[str, Any]] = field(default_factory=list)
    ranking: RankingResult | None = None
    primary_category: str = "trending-open-source"
    is_hidden_gem: bool = False
    gem_score: float | None = None
    mirror_signature: str | None = None


@dataclass
class DiscoverySummary:
    """Outcome summary of one discovery execution."""

    queries_executed: int = 0
    raw_items_seen: int = 0
    unique_candidates: int = 0
    filtered_out: int = 0
    duplicates_skipped: int = 0
    newly_recorded: int = 0
    renamed_detected: int = 0
    selected: list[DiscoveryCandidate] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    rate_limited: bool = False


def normalize_github_repo(raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize and validate a raw GitHub API repository object."""
    if not isinstance(raw, dict):
        return None
    if raw.get("private"):
        return None
    github_id = raw.get("id")
    owner_obj = raw.get("owner") or {}
    owner = str(owner_obj.get("login") or "").strip()
    name = str(raw.get("name") or "").strip()
    full_name = str(raw.get("full_name") or f"{owner}/{name}").strip()
    html_url = str(raw.get("html_url") or f"https://github.com/{full_name}").strip()
    if not github_id or not owner or not name:
        return None
    try:
        canonical_url = validate_github_repo_url(html_url)
    except SecurityError:
        return None
    lic = raw.get("license")
    license_spdx = lic.get("spdx_id") if isinstance(lic, dict) else None
    topics = raw.get("topics") or []
    return {
        "github_id": int(github_id),
        "full_name": full_name,
        "owner": owner,
        "name": name,
        "url": canonical_url,
        "description": raw.get("description"),
        "language": raw.get("language"),
        "topics": [str(t).lower() for t in topics if t],
        "stars": int(raw.get("stargazers_count") or 0),
        "forks": int(raw.get("forks_count") or 0),
        "open_issues": int(raw.get("open_issues_count") or 0),
        "watchers": int(raw.get("watchers_count") or 0),
        "size_kb": int(raw.get("size") or 0),
        "is_fork": bool(raw.get("fork")),
        "is_archived": bool(raw.get("archived")),
        "is_disabled": bool(raw.get("disabled")),
        "license_spdx": license_spdx,
        "default_branch": raw.get("default_branch"),
        "repo_created_at": raw.get("created_at"),
        "repo_updated_at": raw.get("updated_at"),
        "repo_pushed_at": raw.get("pushed_at"),
        "latest_release_tag": None,
        "latest_release_at": None,
        "homepage": raw.get("homepage"),
        "has_readme": raw.get("has_readme"),
        "contributors_count": raw.get("contributors_count"),
        "release_count": raw.get("release_count"),
    }


def _date_str(days_ago: int) -> str:
    return (utc_now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _window_iso_cutoff(window: str) -> str:
    hours = _WINDOW_HOURS.get(window, 24)
    dt = utc_now() - timedelta(hours=hours)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class DiscoveryEngine:
    """Discovers, filters, deduplicates, enriches, and ranks public repositories."""

    def __init__(
        self,
        config: RepoFluxConfig,
        db: Database,
        github: GitHubClient,
        ranking: RankingEngine | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.github = github
        self.ranking = ranking or RankingEngine(
            config.ranking.get("weights"),
            viral_weights=config.ranking.get("viral_weights"),
            viral_tiers=config.ranking.get("viral_thresholds"),
        )
        self.quality_filter = QualityFilter(
            config.quality_filter,
            discovery_config=config.discovery,
            db=db,
        )

    def _base_qualifiers(self, *, min_stars: int | None = None) -> list[str]:
        disc = self.config.discovery
        stars = int(disc.get("minimum_stars", 10)) if min_stars is None else int(min_stars)
        parts = ["is:public"]
        if stars > 0:
            parts.append(f"stars:>={stars}")
        if disc.get("exclude_forks", True):
            parts.append("fork:false")
        if disc.get("exclude_archived", True):
            parts.append("archived:false")
        if disc.get("created_after"):
            parts.append(f"created:>={disc['created_after']}")
        if disc.get("pushed_within_days"):
            parts.append(f"pushed:>={_date_str(int(disc['pushed_within_days']))}")
        for lang in disc.get("languages", [])[:3]:
            parts.append(f"language:{lang}")
        for topic in disc.get("topics", [])[:2]:
            parts.append(f"topic:{topic}")
        return parts

    def build_queries(
        self,
        categories: list[Category],
        *,
        modes_override: list[str] | None = None,
        windows_override: list[str] | None = None,
    ) -> list[tuple[str, str, str, Category | None]]:
        """Build a deduplicated list of ``(mode, query, sort, category)`` search plans."""
        disc = self.config.discovery
        enabled_modes = (
            list(modes_override) if modes_override is not None else list(disc.get("modes", []))
        )
        windows = (
            list(windows_override)
            if windows_override is not None
            else list(disc.get("windows", ["24h", "7d"]))
        )
        if not windows:
            windows = ["24h"]
        min_stars = int(disc.get("minimum_stars", 10))
        cat_by_mode: dict[str, Category] = {}
        cat_by_id: dict[str, Category] = {c.id: c for c in categories}
        for cat in categories:
            if cat.mode != "category" and cat.mode not in cat_by_mode:
                cat_by_mode[cat.mode] = cat

        plan: list[tuple[str, str, str, Category | None]] = []
        seen_queries: set[tuple[str, str]] = set()

        def add(mode: str, qualifiers: list[str], sort: str, cat: Category | None) -> None:
            query = " ".join(q for q in qualifiers if q).strip()
            key = (query, sort)
            if query and key not in seen_queries:
                seen_queries.add(key)
                plan.append((mode, query, sort, cat))

        trending_cat = cat_by_mode.get("trending")
        new_cat = cat_by_mode.get("newly_released")
        viral_cat = cat_by_mode.get("potentially_viral")

        # Windowed trending strategy (6h, 12h, 24h, 48h, 7d, 30d).
        if "trending" in enabled_modes:
            for w in windows:
                cutoff = _window_iso_cutoff(w)
                w_min = max(3, min_stars // 2) if w in {"6h", "12h", "24h"} else min_stars
                add(
                    f"trending:{w}",
                    [*self._base_qualifiers(min_stars=w_min), f"created:>={cutoff}"],
                    "stars",
                    trending_cat,
                )

        if "daily_trending" in enabled_modes:
            add(
                "daily_trending",
                [
                    *self._base_qualifiers(min_stars=max(5, min_stars // 2)),
                    f"created:>={_date_str(2)}",
                ],
                "stars",
                trending_cat,
            )
        if "weekly_trending" in enabled_modes:
            add(
                "weekly_trending",
                [*self._base_qualifiers(min_stars=min_stars), f"created:>={_date_str(7)}"],
                "stars",
                trending_cat,
            )
        if "monthly_trending" in enabled_modes:
            add(
                "monthly_trending",
                [
                    *self._base_qualifiers(min_stars=max(min_stars, 25)),
                    f"created:>={_date_str(30)}",
                ],
                "stars",
                trending_cat,
            )
        if "recently_created" in enabled_modes:
            add(
                "recently_created",
                [*self._base_qualifiers(min_stars=max(5, min_stars)), f"created:>={_date_str(14)}"],
                "stars",
                new_cat,
            )
        if "recently_updated" in enabled_modes:
            add(
                "recently_updated",
                [*self._base_qualifiers(min_stars=max(min_stars, 50)), f"pushed:>={_date_str(3)}"],
                "updated",
                trending_cat,
            )
        if "fast_growing" in enabled_modes:
            add(
                "fast_growing",
                [
                    *self._base_qualifiers(min_stars=max(min_stars, 100)),
                    f"created:>={_date_str(45)}",
                ],
                "stars",
                viral_cat,
            )
        if "most_starred" in enabled_modes:
            add(
                "most_starred",
                [
                    *self._base_qualifiers(min_stars=max(min_stars, 500)),
                    f"pushed:>={_date_str(120)}",
                ],
                "stars",
                trending_cat,
            )
        if "newly_released" in enabled_modes:
            add(
                "newly_released",
                [
                    *self._base_qualifiers(min_stars=max(5, min_stars)),
                    f"created:>={_date_str(21)}",
                    f"pushed:>={_date_str(7)}",
                ],
                "updated",
                new_cat,
            )

        # Discovery Engine V2 specialized strategies.
        if "hidden_gems" in enabled_modes and self.config.hidden_gems.get("enabled", True):
            gem_queries = build_hidden_gem_queries(
                self.config.hidden_gems,
                base_qualifiers=self._base_qualifiers(min_stars=0),
                categories=categories,
            )
            for gq, gsort, gcat in gem_queries:
                add("hidden_gems", [gq], gsort, gcat or viral_cat)

        if "high_potential" in enabled_modes:
            add(
                "high_potential",
                [
                    *self._base_qualifiers(min_stars=max(20, min_stars)),
                    f"created:>={_date_str(60)}",
                    "forks:>=5",
                    f"pushed:>={_date_str(14)}",
                ],
                "stars",
                viral_cat,
            )

        v2_topic_strategies: dict[str, tuple[str, int, int, str]] = {
            "popular_cybersecurity": (
                "(topic:cybersecurity OR topic:infosec OR topic:security-tools)",
                max(min_stars, 50),
                120,
                "cybersecurity",
            ),
            "emerging_security": (
                "(topic:cybersecurity OR topic:infosec OR topic:appsec)",
                max(10, min_stars),
                30,
                "cybersecurity",
            ),
            "new_bug_bounty": (
                "(topic:bug-bounty OR topic:bugbounty OR topic:recon OR topic:vulnerability-scanner)",
                max(5, min_stars),
                60,
                "bug-bounty",
            ),
            "ethical_hacking_pentest": (
                "(topic:pentesting OR topic:ethical-hacking OR topic:red-team OR topic:offensive-security)",
                max(10, min_stars),
                90,
                "penetration-testing",
            ),
            "osint_repos": (
                "(topic:osint OR topic:threat-intelligence OR topic:reconnaissance)",
                max(5, min_stars),
                90,
                "osint",
            ),
            "defensive_security": (
                "(topic:blue-team OR topic:soc OR topic:detection-engineering OR topic:dfir OR topic:siem)",
                max(5, min_stars),
                120,
                "defensive-security",
            ),
            "developer_automation": (
                "(topic:automation OR topic:devtools OR topic:cli OR topic:devops)",
                max(15, min_stars),
                60,
                "developer-tools",
            ),
        }
        for strat_name, (expr, s_min, days, cat_id) in v2_topic_strategies.items():
            if strat_name in enabled_modes:
                add(
                    strat_name,
                    [expr, *self._base_qualifiers(min_stars=s_min), f"pushed:>={_date_str(days)}"],
                    "stars",
                    cat_by_id.get(cat_id),
                )

        # Optional open-source AI tools strategy (only runs if explicitly enabled by user or category).
        ai_cat = cat_by_id.get("ai-tools")
        if "ai_tools" in enabled_modes or (ai_cat is not None and ai_cat.enabled):
            add(
                "ai_tools",
                [
                    "(topic:ai-tools OR topic:llm OR topic:machine-learning OR topic:open-source-ai)",
                    *self._base_qualifiers(min_stars=max(25, min_stars)),
                    f"pushed:>={_date_str(45)}",
                ],
                "stars",
                ai_cat,
            )

        if "category" in enabled_modes:
            recent_push = f"pushed:>={_date_str(180)}"
            for cat in categories:
                if cat.mode != "category":
                    continue
                cat_min = cat.min_stars if cat.min_stars is not None else min_stars
                base = self._base_qualifiers(min_stars=cat_min)
                if cat.languages:
                    base.extend(f"language:{lang}" for lang in cat.languages[:2])
                if cat.topics:
                    topic_expr = " OR ".join(f"topic:{t}" for t in cat.topics[:4])
                    add("category", [f"({topic_expr})", *base, recent_push], "stars", cat)
                elif cat.keywords:
                    kw = cat.keywords[0]
                    quoted = f'"{kw}"' if " " in kw else kw
                    add(
                        "category",
                        [quoted, "in:name,description", *base, recent_push],
                        "stars",
                        cat,
                    )

        custom_keywords = [str(k).strip() for k in (disc.get("keywords") or []) if str(k).strip()]
        for raw_kw in custom_keywords[:20]:
            safe_kw = raw_kw.replace('"', "").strip()
            if safe_kw:
                q_kw = f'"{safe_kw}"' if " " in safe_kw else safe_kw
                add(
                    "category",
                    [q_kw, "in:name,description,readme", *base, f"pushed:>={_date_str(180)}"],
                    "stars",
                    None,
                )

        return plan

    def _passes_filters(self, repo: dict[str, Any]) -> bool:
        disc = self.config.discovery
        if disc.get("exclude_forks", True) and repo["is_fork"]:
            return False
        if disc.get("exclude_archived", True) and repo["is_archived"]:
            return False
        if disc.get("exclude_disabled", True) and repo["is_disabled"]:
            return False
        if disc.get("exclude_empty", True) and repo["size_kb"] <= 0:
            return False
        if repo["stars"] < int(disc.get("minimum_stars", 10)):
            return False
        excluded_owners = {str(o).lower() for o in disc.get("excluded_owners", [])}
        if repo["owner"].lower() in excluded_owners:
            return False
        excluded_topics = {str(t).lower() for t in disc.get("excluded_topics", [])}
        if excluded_topics and excluded_topics.intersection(repo["topics"]):
            return False
        langs = {str(x).lower() for x in disc.get("languages", [])}
        if langs and (repo.get("language") or "").lower() not in langs:
            return False
        required_topics = {str(t).lower() for t in disc.get("topics", [])}
        if required_topics and not required_topics.intersection(repo["topics"]):
            return False
        if disc.get("created_after"):
            cutoff = parse_iso(str(disc["created_after"]))
            created = parse_iso(repo.get("repo_created_at"))
            if cutoff and created and created < cutoff:
                return False
        if disc.get("pushed_within_days"):
            cutoff = utc_now() - timedelta(days=int(disc["pushed_within_days"]))
            pushed = parse_iso(repo.get("repo_pushed_at"))
            if pushed and pushed < cutoff:
                return False
        return True

    def _match_categories(self, repo: dict[str, Any], categories: list[Category]) -> list[Category]:
        topics = set(repo.get("topics", []))
        haystack = f"{repo['name']} {repo.get('description') or ''}".lower()
        matched: list[Category] = []
        for cat in categories:
            if cat.mode != "category":
                continue
            if any(t.lower() in topics for t in cat.topics) or any(
                kw.lower() in haystack for kw in cat.keywords
            ):
                matched.append(cat)
        return matched

    def discover(
        self,
        *,
        max_repositories: int | None = None,
        categories: list[Category] | None = None,
        dry_run: bool = False,
        modes_override: list[str] | None = None,
        windows_override: list[str] | None = None,
        hidden_gems_only: bool = False,
        on_category: Any | None = None,
    ) -> DiscoverySummary:
        """Execute discovery, persist observations, filter, rank, and select top repos."""
        summary = DiscoverySummary()
        disc = self.config.discovery
        limit = int(
            max_repositories if max_repositories is not None else disc["max_repositories_per_scan"]
        )
        per_page = int(disc.get("per_page", 30))
        max_pages = int(disc.get("max_pages_per_query", 2))
        if not self.github.authenticated:
            max_pages = min(max_pages, 1)

        if hidden_gems_only and modes_override is None:
            modes_override = ["hidden_gems"]

        active_categories = (
            categories if categories is not None else self.config.categories_registry.load_enabled()
        )
        queries = self.build_queries(
            active_categories,
            modes_override=modes_override,
            windows_override=windows_override,
        )
        # Rate-limit-aware cap when search quota is very low.
        search_rl = getattr(self.github, "rate_limits", {}).get("search")
        if search_rl is not None and getattr(search_rl, "remaining", 99) <= 2:
            queries = queries[: max(1, int(search_rl.remaining))]

        candidates: dict[int, DiscoveryCandidate] = {}
        qf_enabled = bool(self.config.quality_filter.get("enabled", True))
        req_cat = bool(self.config.quality_filter.get("require_selected_category", False))

        for mode, query, sort, cat in queries:
            if on_category is not None and cat is not None:
                try:
                    on_category(cat.name)
                except Exception as exc:
                    log.debug("on_category callback failed for %s: %s", cat.name, exc)
            try:
                raw_items = self.github.search_repositories(
                    query,
                    sort=sort,
                    order="desc",
                    per_page=per_page,
                    max_pages=max_pages,
                )
                summary.queries_executed += 1
            except GitHubRateLimitError as exc:
                log.warning("Stopping remaining discovery queries due to rate limit: %s", exc)
                summary.rate_limited = True
                summary.errors.append(str(exc))
                break
            except GitHubAPIError as exc:
                log.warning("Discovery query failed (%s): %s", mode, exc)
                summary.errors.append(str(exc))
                continue

            for raw in raw_items:
                summary.raw_items_seen += 1
                normalized = normalize_github_repo(raw)
                if normalized is None:
                    summary.filtered_out += 1
                    continue
                if not hidden_gems_only and not self._passes_filters(normalized):
                    summary.filtered_out += 1
                    continue
                gid = normalized["github_id"]
                cand = candidates.get(gid)
                if cand is None:
                    cand = DiscoveryCandidate(repo=normalized)
                    candidates[gid] = cand
                cand.modes.add(mode)
                if cat is not None:
                    cand.matched_categories[cat.id] = cat
                for inferred in self._match_categories(normalized, active_categories):
                    cand.matched_categories[inferred.id] = inferred

        summary.unique_candidates = len(candidates)
        eligible: list[DiscoveryCandidate] = []
        dup_enabled = bool(self.config.database.get("duplicate_prevention", True))

        for gid, cand in candidates.items():
            matched_list = list(cand.matched_categories.values())
            primary = self._pick_primary_category(matched_list, cand.modes)
            cand.primary_category = primary

            # Run QualityFilter V2 (allowlist, blocklist, spam/tutorial/abandoned/mirror).
            if qf_enabled:
                min_s = (
                    int(self.config.hidden_gems.get("minimum_stars", 5))
                    if hidden_gems_only
                    else int(disc.get("minimum_stars", 10))
                )
                decision = self.quality_filter.evaluate(
                    cand.repo,
                    matched_category_ids=[c.id for c in matched_list],
                    require_category_match=req_cat and not hidden_gems_only,
                    minimum_stars=min_s,
                )
                cand.mirror_signature = decision.mirror_signature
                if not decision.accepted:
                    summary.filtered_out += 1
                    if not dry_run and hasattr(self.db, "record_rejection"):
                        self.db.record_rejection(
                            gid,
                            cand.repo["full_name"],
                            decision.summary(),
                            discovery_mode=sorted(cand.modes)[0] if cand.modes else "category",
                        )
                    continue

            prior = self.db.get_latest_observation(gid)
            cand.prior_observation = prior
            obs_list = (
                self.db.get_observations(gid, limit=250)
                if hasattr(self.db, "get_observations")
                else ([prior] if prior else [])
            )
            cand.observations = obs_list

            if not dry_run:
                _, is_new, was_renamed = self.db.upsert_repository(
                    cand.repo,
                    category=primary,
                    categories=[c.id for c in matched_list] or [primary],
                    discovery_mode=sorted(cand.modes)[0] if cand.modes else "category",
                )
                if is_new:
                    summary.newly_recorded += 1
                if was_renamed:
                    summary.renamed_detected += 1
                if cand.mirror_signature and hasattr(self.db, "update_repository_enrichment"):
                    self.db.update_repository_enrichment(
                        gid,
                        homepage=cand.repo.get("homepage"),
                        mirror_signature=cand.mirror_signature,
                    )
                self.db.record_observation(
                    gid,
                    stars=cand.repo["stars"],
                    forks=cand.repo["forks"],
                    open_issues=cand.repo["open_issues"],
                    watchers=cand.repo["watchers"],
                    pushed_at=cand.repo.get("repo_pushed_at"),
                )

            if dup_enabled and self.db.is_duplicate_handled(gid):
                summary.duplicates_skipped += 1
                continue

            cand.ranking = self.ranking.score(
                cand.repo,
                prior_observation=prior,
                observations=obs_list,
                matched_categories=matched_list,
            )
            eligible.append(cand)

        if not dry_run and summary.duplicates_skipped > 0:
            self.db.increment_state_int("duplicates_skipped_total", summary.duplicates_skipped)

        # Preliminary sort, then enrich top candidates with release / README / contributor metadata.
        eligible.sort(
            key=lambda c: (
                c.ranking.viral_score if c.ranking and c.ranking.viral_score else 0.0,
                c.ranking.total_score if c.ranking else 0.0,
            ),
            reverse=True,
        )
        enrich_limit = int(disc.get("release_enrichment_limit", 20))
        if not self.github.authenticated:
            enrich_limit = min(enrich_limit, 5)
        for cand in eligible[: max(limit, enrich_limit)]:
            if summary.rate_limited:
                break
            owner = cand.repo["owner"]
            name = cand.repo["name"]
            changed = False
            try:
                rel = self.github.get_latest_release(owner, name)
                if rel:
                    cand.repo["latest_release_tag"] = rel.get("tag_name")
                    cand.repo["latest_release_at"] = rel.get("published_at") or rel.get(
                        "created_at"
                    )
                    changed = True
            except GitHubRateLimitError:
                summary.rate_limited = True
                break
            except GitHubAPIError:
                pass

            if not summary.rate_limited and hasattr(self.github, "has_readme"):
                try:
                    has_rm = self.github.has_readme(owner, name)
                    if has_rm is not None:
                        cand.repo["has_readme"] = has_rm
                        changed = True
                except GitHubRateLimitError:
                    summary.rate_limited = True
                except Exception as exc:
                    log.debug("README enrichment failed for %s/%s: %s", owner, name, exc)

            if not summary.rate_limited and hasattr(self.github, "get_contributors_count"):
                try:
                    cc = self.github.get_contributors_count(owner, name)
                    if cc is not None:
                        cand.repo["contributors_count"] = cc
                        changed = True
                except GitHubRateLimitError:
                    summary.rate_limited = True
                except Exception as exc:
                    log.debug("Contributor enrichment failed for %s/%s: %s", owner, name, exc)

            if changed:
                cand.ranking = self.ranking.score(
                    cand.repo,
                    prior_observation=cand.prior_observation,
                    observations=cand.observations,
                    matched_categories=list(cand.matched_categories.values()),
                )
                if not dry_run and hasattr(self.db, "update_repository_enrichment"):
                    self.db.update_repository_enrichment(
                        cand.repo["github_id"],
                        has_readme=cand.repo.get("has_readme"),
                        contributors_count=cand.repo.get("contributors_count"),
                        release_count=cand.repo.get("release_count"),
                    )

        # Evaluate hidden-gem eligibility when enabled.
        gem_cfg = self.config.hidden_gems
        if gem_cfg.get("enabled", True):
            for cand in eligible:
                if "hidden_gems" in cand.modes or hidden_gems_only:
                    ev = evaluate_hidden_gem(
                        cand.repo,
                        gem_cfg,
                        matched_categories=list(cand.matched_categories.values()),
                        viral_engine=self.ranking.viral_engine,
                    )
                    cand.is_hidden_gem = ev.qualified
                    cand.gem_score = ev.gem_score

        if not dry_run:
            for cand in eligible:
                if cand.ranking is not None:
                    self.db.update_ranking(
                        cand.repo["github_id"],
                        score=cand.ranking.total_score,
                        breakdown=cand.ranking.to_breakdown(),
                        primary_category=cand.primary_category,
                        latest_release_tag=cand.repo.get("latest_release_tag"),
                        latest_release_at=cand.repo.get("latest_release_at"),
                        viral_score=cand.ranking.viral_score,
                        viral_tier=cand.ranking.viral_tier,
                        viral_breakdown=cand.ranking.viral_breakdown,
                        velocity_label=cand.ranking.velocity_label,
                        stars_per_day_measured=cand.ranking.stars_per_day_measured,
                        is_hidden_gem=cand.is_hidden_gem,
                        gem_score=cand.gem_score,
                    )

        min_viral = float(self.config.ranking.get("minimum_viral_score", 0.0) or 0.0)
        if hidden_gems_only:
            eligible = [c for c in eligible if c.is_hidden_gem]
        elif min_viral > 0:
            eligible = [c for c in eligible if c.ranking and c.ranking.viral_score >= min_viral]

        eligible.sort(
            key=lambda c: (
                c.gem_score
                if (hidden_gems_only and c.gem_score is not None)
                else (c.ranking.viral_score if c.ranking else 0.0),
                c.ranking.total_score if c.ranking else 0.0,
                c.repo["stars"],
                -c.repo["github_id"],
            ),
            reverse=True,
        )

        # Apply mild per-category diversity cap, then backfill if fewer than limit.
        per_cat_cap = int(disc.get("max_per_category_per_scan", 4))
        selected: list[DiscoveryCandidate] = []
        deferred: list[DiscoveryCandidate] = []
        cat_counts: dict[str, int] = {}
        for cand in eligible:
            if len(selected) >= limit:
                break
            count = cat_counts.get(cand.primary_category, 0)
            if count < per_cat_cap:
                selected.append(cand)
                cat_counts[cand.primary_category] = count + 1
            else:
                deferred.append(cand)
        for cand in deferred:
            if len(selected) >= limit:
                break
            selected.append(cand)

        summary.selected = selected
        return summary

    @staticmethod
    def _pick_primary_category(matched: list[Category], modes: set[str]) -> str:
        specific = [c for c in matched if c.mode == "category"]
        if specific:
            specific.sort(key=lambda c: (-float(c.weight), c.id))
            return specific[0].id
        if matched:
            matched_sorted = sorted(matched, key=lambda c: (-float(c.weight), c.id))
            return matched_sorted[0].id
        if "newly_released" in modes or "recently_created" in modes:
            return "newly-released"
        if "fast_growing" in modes:
            return "potentially-viral"
        return "trending-open-source"
