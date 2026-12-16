"""Transparent, configurable repository ranking engine.

Explicitly distinguishes *measured growth* (computed strictly from prior SQLite
observations) from *estimated popularity* (derived from current public GitHub metadata).
Never fabricates statistics.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from repoflux.categories import Category
from repoflux.utils import parse_iso, utc_now
from repoflux.velocity import analyze_observations

DEFAULT_WEIGHTS: dict[str, float] = {
    "total_stars": 1.0,
    "observed_growth": 2.5,
    "stars_velocity_estimated": 1.8,
    "freshness": 1.5,
    "forks": 0.7,
    "recent_activity": 1.2,
    "release_activity": 1.0,
    "category_relevance": 1.4,
    "repo_quality": 0.6,
}


@dataclass(frozen=True)
class RankingResult:
    """Detailed ranking output for a candidate repository."""

    total_score: float
    measured_growth: dict[str, Any]
    estimated_popularity: dict[str, Any]
    components: dict[str, float]
    weights: dict[str, float]
    viral_score: float = 0.0
    viral_tier: str = "Low"
    viral_breakdown: dict[str, Any] | None = None
    velocity_label: str = "insufficient_data"
    stars_per_day_measured: float | None = None

    def to_breakdown(self) -> dict[str, Any]:
        data = {
            "total_score": round(self.total_score, 4),
            "measured_growth": self.measured_growth,
            "estimated_popularity": self.estimated_popularity,
            "components": {k: round(v, 4) for k, v in self.components.items()},
            "weights": {k: round(float(v), 4) for k, v in self.weights.items()},
            "viral_score": round(self.viral_score, 2),
            "viral_tier": self.viral_tier,
            "velocity_label": self.velocity_label,
        }
        if self.viral_breakdown is not None:
            data["viral_breakdown"] = self.viral_breakdown
        return data


def _log_norm(value: float, scale: float) -> float:
    """Smoothly map non-negative *value* into ``[0.0, 1.0]`` via log scaling."""
    if value <= 0 or scale <= 0:
        return 0.0
    return min(1.0, math.log1p(value) / math.log1p(scale))


def compute_measured_growth(
    current_stars: int,
    prior_observation: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute measured star growth solely from an earlier stored observation."""
    if prior_observation is None:
        return {
            "has_prior_observation": False,
            "stars_gained": None,
            "hours_elapsed": None,
            "measured_stars_per_day": None,
        }
    ref_now = now or utc_now()
    prev_dt = parse_iso(prior_observation.get("observed_at"))
    prev_stars = int(prior_observation.get("stars", 0))
    if prev_dt is None:
        return {
            "has_prior_observation": False,
            "stars_gained": None,
            "hours_elapsed": None,
            "measured_stars_per_day": None,
        }
    hours = max(0.0, (ref_now - prev_dt).total_seconds() / 3600.0)
    gained = int(current_stars) - prev_stars
    if hours < 0.05:  # Less than 3 minutes: avoid noisy extrapolation.
        rate: float | None = None
    else:
        rate = round((gained / hours) * 24.0, 3)
    return {
        "has_prior_observation": True,
        "stars_gained": gained,
        "hours_elapsed": round(hours, 3),
        "measured_stars_per_day": rate,
    }


def compute_category_relevance(
    repo: dict[str, Any],
    matched_categories: list[Category],
) -> float:
    """Score relevance ``[0.0, 1.0]`` based on topic, keyword, and language overlap."""
    if not matched_categories:
        return 0.25
    repo_topics = {str(t).lower() for t in repo.get("topics", [])}
    haystack = " ".join(
        [
            str(repo.get("name", "")),
            str(repo.get("description") or ""),
            " ".join(repo_topics),
        ]
    ).lower()
    repo_lang = str(repo.get("language") or "").lower()

    best = 0.0
    for cat in matched_categories:
        score = 0.35 if cat.mode in {"trending", "newly_released", "potentially_viral"} else 0.15
        if cat.topics:
            topic_hits = sum(1 for t in cat.topics if t.lower() in repo_topics)
            score += min(0.5, topic_hits * 0.25)
        if cat.keywords:
            kw_hits = sum(1 for kw in cat.keywords if kw.lower() in haystack)
            score += min(0.3, kw_hits * 0.15)
        if cat.languages and repo_lang and any(lang.lower() == repo_lang for lang in cat.languages):
            score += 0.15
        score *= max(0.2, min(2.0, float(cat.weight)))
        best = max(best, score)

    multi_bonus = min(0.15, max(0, len(matched_categories) - 1) * 0.05)
    return min(1.0, best + multi_bonus)


class RankingEngine:
    """Configurable weighted scoring engine paired with ViralScore & velocity."""

    def __init__(
        self,
        weights: dict[str, float] | None = None,
        *,
        viral_weights: dict[str, float] | None = None,
        viral_tiers: dict[str, float] | None = None,
    ) -> None:
        merged = dict(DEFAULT_WEIGHTS)
        if weights:
            for k, v in weights.items():
                if k in merged:
                    merged[k] = max(0.0, float(v))
        self.weights = merged
        from repoflux.viral_score import ViralScoreEngine

        self.viral_engine = ViralScoreEngine(weights=viral_weights, thresholds=viral_tiers)

    def score(
        self,
        repo: dict[str, Any],
        *,
        prior_observation: dict[str, Any] | None = None,
        observations: list[dict[str, Any]] | None = None,
        matched_categories: list[Category] | None = None,
        now: datetime | None = None,
    ) -> RankingResult:
        ref_now = now or utc_now()
        stars = max(0, int(repo.get("stars", 0)))
        forks = max(0, int(repo.get("forks", 0)))
        created_dt = parse_iso(repo.get("repo_created_at"))
        pushed_dt = parse_iso(repo.get("repo_pushed_at"))
        release_dt = parse_iso(repo.get("latest_release_at"))

        age_days = (
            max(0.5, (ref_now - created_dt).total_seconds() / 86400.0) if created_dt else 365.0
        )
        pushed_days = (
            max(0.0, (ref_now - pushed_dt).total_seconds() / 86400.0) if pushed_dt else 180.0
        )

        # 1. Total stars (log scale saturating gently around 25k stars so established repos remain competitive).
        c_total_stars = _log_norm(stars, 25000.0)

        # 2. Measured growth (only when prior observation exists; neutral-low 0.0 if unseen).
        measured = compute_measured_growth(stars, prior_observation, now=ref_now)
        if measured["has_prior_observation"] and (measured["stars_gained"] or 0) > 0:
            gained = float(measured["stars_gained"])
            rate = float(measured["measured_stars_per_day"] or 0.0)
            c_observed_growth = min(
                1.0, 0.45 * _log_norm(gained, 500.0) + 0.55 * _log_norm(rate, 250.0)
            )
        else:
            c_observed_growth = 0.0

        # 3. Estimated velocity from public metadata (stars / age_days).
        est_stars_per_day = stars / age_days
        c_velocity_est = _log_norm(est_stars_per_day, 150.0)

        # 4. Freshness: boosts promising young projects without dropping established repos to zero.
        if age_days <= 7:
            c_freshness = 1.0
        elif age_days <= 30:
            c_freshness = 0.85
        elif age_days <= 90:
            c_freshness = 0.65
        elif age_days <= 365:
            c_freshness = 0.42
        else:
            c_freshness = max(0.18, 0.42 * math.exp(-(age_days - 365.0) / 1460.0))

        # 5. Forks (community adoption / reuse signal).
        c_forks = _log_norm(forks, 4000.0)

        # 6. Recent commit / push activity.
        if pushed_days <= 2:
            c_recent_activity = 1.0
        elif pushed_days <= 7:
            c_recent_activity = 0.85
        elif pushed_days <= 30:
            c_recent_activity = 0.6
        elif pushed_days <= 90:
            c_recent_activity = 0.35
        else:
            c_recent_activity = 0.1

        # 7. Release activity.
        c_release = 0.0
        if release_dt is not None:
            rel_days = max(0.0, (ref_now - release_dt).total_seconds() / 86400.0)
            if rel_days <= 7:
                c_release = 1.0
            elif rel_days <= 30:
                c_release = 0.75
            elif rel_days <= 90:
                c_release = 0.45
            else:
                c_release = 0.2
        elif repo.get("latest_release_tag"):
            c_release = 0.35

        # 8. Category relevance.
        c_relevance = compute_category_relevance(repo, matched_categories or [])

        # 9. Basic repository metadata completeness.
        c_quality = 0.0
        if (repo.get("description") or "").strip():
            c_quality += 0.35
        if repo.get("license_spdx") and repo.get("license_spdx") != "NOASSERTION":
            c_quality += 0.2
        if repo.get("topics"):
            c_quality += 0.25
        if int(repo.get("size_kb", 0)) > 0:
            c_quality += 0.2

        components = {
            "total_stars": c_total_stars,
            "observed_growth": c_observed_growth,
            "stars_velocity_estimated": c_velocity_est,
            "freshness": c_freshness,
            "forks": c_forks,
            "recent_activity": c_recent_activity,
            "release_activity": c_release,
            "category_relevance": c_relevance,
            "repo_quality": c_quality,
        }

        # When a repo has no prior observation yet, exclude observed_growth from denominator
        # so brand-new promising repos aren't unfairly penalized below already-seen repos;
        # once observed twice with growth, observed_growth lifts them cleanly.
        effective_weights = dict(self.weights)
        if not measured["has_prior_observation"]:
            effective_weights["observed_growth"] = 0.0

        weight_sum = sum(effective_weights.values()) or 1.0
        weighted = sum(components[k] * effective_weights[k] for k in components)
        total_score = (weighted / weight_sum) * 100.0

        viral_potential = (
            0.45 * c_velocity_est
            + 0.30 * c_freshness
            + 0.15 * c_recent_activity
            + 0.10 * (c_observed_growth if measured["has_prior_observation"] else c_forks)
        ) * 100.0

        estimated = {
            "age_days": round(age_days, 2),
            "estimated_stars_per_day": round(est_stars_per_day, 3),
            "viral_potential_score": round(viral_potential, 2),
            "basis": "public_metadata_estimate",
        }

        if obs_list := (
            observations
            if observations is not None
            else ([prior_observation] if prior_observation else [])
        ):
            vel_report = analyze_observations(
                int(repo.get("github_id", 0)),
                obs_list,
                current_stars=stars,
                current_forks=forks,
                current_open_issues=int(repo.get("open_issues", 0)),
                repo_created_at=repo.get("repo_created_at"),
                repo_pushed_at=repo.get("repo_pushed_at"),
                now=ref_now,
            )
        else:
            vel_report = None

        v_res = self.viral_engine.score(
            repo,
            velocity=vel_report,
            matched_categories=matched_categories,
            now=ref_now,
        )

        return RankingResult(
            total_score=round(total_score, 4),
            measured_growth=measured,
            estimated_popularity=estimated,
            components=components,
            weights=effective_weights,
            viral_score=v_res.score,
            viral_tier=v_res.tier,
            viral_breakdown=v_res.to_dict(),
            velocity_label=vel_report.classification if vel_report else "insufficient_data",
            stars_per_day_measured=vel_report.best_stars_per_day if vel_report else None,
        )
