"""Dedicated Hidden Gem Discovery Engine.

Surfaces active, documented, relevant repositories that have not yet received
widespread star counts. Low star count alone is NEVER treated as proof of future
popularity or software safety.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from repoflux.categories import Category
from repoflux.utils import parse_iso, utc_now
from repoflux.velocity import VelocityReport
from repoflux.viral_score import ViralScoreEngine, ViralScoreResult


@dataclass(frozen=True)
class HiddenGemEvaluation:
    """Result of checking whether a repository qualifies as a hidden gem."""

    qualified: bool
    gem_score: float
    reasons: list[str]
    viral: ViralScoreResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "qualified": self.qualified,
            "gem_score": round(self.gem_score, 2),
            "reasons": list(self.reasons),
            "viral_score": self.viral.score if self.viral else None,
        }


def build_hidden_gem_queries(
    cfg: dict[str, Any],
    *,
    base_qualifiers: list[str],
    categories: list[Category] | None = None,
    now: datetime | None = None,
) -> list[tuple[str, str, Category | None]]:
    """Build GitHub search queries targeting low-star, recently active repositories."""
    ref_now = now or utc_now()
    min_stars = max(0, int(cfg.get("minimum_stars", 5)))
    max_stars = max(min_stars, int(cfg.get("maximum_stars", 500)))
    max_age = max(1, int(cfg.get("max_age_days", 180)))
    pushed_days = max(1, int(cfg.get("pushed_within_days", 30)))

    created_since = (ref_now - timedelta(days=max_age)).strftime("%Y-%m-%d")
    pushed_since = (ref_now - timedelta(days=pushed_days)).strftime("%Y-%m-%d")
    # Strip any stars:>= qualifier from base_qualifiers before adding our exact band.
    cleaned_base = [q for q in base_qualifiers if not q.lower().startswith("stars:")]
    band = f"stars:{min_stars}..{max_stars}"

    plans: list[tuple[str, str, Category | None]] = [
        (
            " ".join(
                [*cleaned_base, band, f"created:>={created_since}", f"pushed:>={pushed_since}"]
            ),
            "updated",
            None,
        ),
        (
            " ".join(
                [*cleaned_base, band, f"created:>={created_since}", f"pushed:>={pushed_since}"]
            ),
            "stars",
            None,
        ),
    ]

    for cat in (categories or [])[:4]:
        if cat.mode != "category" or not cat.topics:
            continue
        topic_expr = " OR ".join(f"topic:{t}" for t in cat.topics[:3])
        plans.append(
            (
                " ".join(
                    [
                        f"({topic_expr})",
                        *cleaned_base,
                        band,
                        f"created:>={created_since}",
                        f"pushed:>={pushed_since}",
                    ]
                ),
                "updated",
                cat,
            )
        )
    return plans


def evaluate_hidden_gem(
    repo: dict[str, Any],
    cfg: dict[str, Any],
    *,
    matched_categories: list[Category] | None = None,
    velocity: VelocityReport | None = None,
    viral_engine: ViralScoreEngine | None = None,
    now: datetime | None = None,
) -> HiddenGemEvaluation:
    """Evaluate a repository against configurable hidden-gem quality criteria."""
    ref_now = now or utc_now()
    reasons: list[str] = []

    stars = int(repo.get("stars", 0))
    min_stars = int(cfg.get("minimum_stars", 5))
    max_stars = int(cfg.get("maximum_stars", 500))
    max_age = int(cfg.get("max_age_days", 180))
    pushed_days = int(cfg.get("pushed_within_days", 30))
    require_readme = bool(cfg.get("require_readme", True))
    require_release = bool(cfg.get("require_release", False))
    require_category = bool(cfg.get("require_category_relevance", False))
    min_growth = cfg.get("min_observed_growth")

    if repo.get("is_archived") or repo.get("is_disabled") or repo.get("is_fork"):
        reasons.append("archived/disabled/fork excluded")
    if int(repo.get("size_kb", 0)) < int(cfg.get("min_size_kb", 5)):
        reasons.append("repository too small/empty")
    if stars < min_stars or stars > max_stars:
        reasons.append(f"stars {stars} outside [{min_stars}, {max_stars}]")

    created_dt = parse_iso(repo.get("repo_created_at"))
    if created_dt is not None:
        age = (ref_now - created_dt).total_seconds() / 86400.0
        if age > max_age:
            reasons.append(f"age {age:.0f}d exceeds {max_age}d")
    pushed_dt = parse_iso(repo.get("repo_pushed_at"))
    if pushed_dt is not None:
        inactive = (ref_now - pushed_dt).total_seconds() / 86400.0
        if inactive > pushed_days:
            reasons.append(f"inactive for {inactive:.0f}d (max {pushed_days}d)")
    elif pushed_days > 0:
        reasons.append("missing push timestamp")

    desc = (repo.get("description") or "").strip()
    if len(desc) < int(cfg.get("min_description_length", 15)):
        reasons.append("description missing or too short")

    if require_readme and repo.get("has_readme") is False:
        reasons.append("missing README")
    if require_release and not (repo.get("latest_release_tag") or repo.get("latest_release_at")):
        reasons.append("no public release")
    if require_category and not matched_categories:
        reasons.append("no matching category")

    if min_growth is not None and velocity is not None:
        gained = velocity.latest_delta_stars
        if gained is None or gained < int(min_growth):
            reasons.append(f"observed growth below threshold ({gained} < {min_growth})")

    if reasons:
        return HiddenGemEvaluation(False, 0.0, reasons)

    engine = viral_engine or ViralScoreEngine()
    viral = engine.score(
        repo, velocity=velocity, matched_categories=matched_categories, now=ref_now
    )

    # Reward concrete substance (docs, activity, release, growth, license) — NOT low stars alone.
    substance = 0.0
    if repo.get("has_readme") is True:
        substance += 15.0
    if repo.get("latest_release_tag"):
        substance += 10.0
    if repo.get("license_spdx") and repo.get("license_spdx") != "NOASSERTION":
        substance += 5.0
    if len(repo.get("topics") or []) >= 2:
        substance += 5.0
    if velocity and velocity.best_stars_per_day and velocity.best_stars_per_day > 0:
        substance += 10.0
    gem_score = min(100.0, 0.65 * viral.score + substance)
    min_gem_score = float(cfg.get("minimum_gem_score", 35.0))
    if gem_score < min_gem_score:
        return HiddenGemEvaluation(
            False, gem_score, [f"gem quality score {gem_score:.1f} < {min_gem_score:.1f}"], viral
        )
    return HiddenGemEvaluation(True, gem_score, ["qualified hidden gem"], viral)
