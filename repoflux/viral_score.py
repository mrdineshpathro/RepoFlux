"""RepoFlux ViralScore Engine (0-100 estimated popularity score).

Combines normalized growth, activity, freshness, documentation, release, and category
relevance metrics without automatically favoring older high-star repositories.
Never fabricates historical observations or guarantees future popularity.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from repoflux.categories import Category
from repoflux.ranking import compute_category_relevance
from repoflux.utils import parse_iso, utc_now
from repoflux.velocity import VelocityReport

DEFAULT_VIRAL_WEIGHTS: dict[str, float] = {
    "star_growth_velocity": 35.0,
    "recent_activity": 15.0,
    "fork_growth": 10.0,
    "repository_freshness": 15.0,
    "documentation_quality": 10.0,
    "release_activity": 10.0,
    "category_relevance": 5.0,
}

DEFAULT_VIRAL_THRESHOLDS: dict[str, float] = {
    "extreme": 90.0,
    "high": 75.0,
    "promising": 50.0,
    "moderate": 25.0,
}


def _log_norm(value: float, scale: float) -> float:
    if value <= 0 or scale <= 0:
        return 0.0
    return min(1.0, math.log1p(value) / math.log1p(scale))


def classify_viral_score(score: float, thresholds: dict[str, float] | None = None) -> str:
    """Map a 0-100 ViralScore to its human-readable estimated potential tier."""
    th = {**DEFAULT_VIRAL_THRESHOLDS, **(thresholds or {})}
    if score >= float(th["extreme"]):
        return "Extreme potential"
    if score >= float(th["high"]):
        return "High potential"
    if score >= float(th["promising"]):
        return "Promising"
    if score >= float(th["moderate"]):
        return "Moderate"
    return "Low"


@dataclass(frozen=True)
class ViralScoreResult:
    """Structured ViralScore calculation output."""

    score: float
    tier: str
    components: dict[str, float]
    weights: dict[str, float]
    basis: str  # "measured_and_estimated" | "public_metadata_estimate"
    signals: dict[str, Any]
    disclaimer: str = (
        "Estimated popularity score based on current public GitHub metadata and stored "
        "observations. Does not guarantee future popularity or software safety."
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 2),
            "tier": self.tier,
            "basis": self.basis,
            "components": {k: round(v, 4) for k, v in self.components.items()},
            "weights": {k: round(float(v), 4) for k, v in self.weights.items()},
            "signals": self.signals,
            "disclaimer": self.disclaimer,
        }


class ViralScoreEngine:
    """Configurable 0-100 RepoFlux ViralScore calculator."""

    def __init__(
        self,
        weights: dict[str, float] | None = None,
        thresholds: dict[str, float] | None = None,
    ) -> None:
        merged = dict(DEFAULT_VIRAL_WEIGHTS)
        if weights:
            for key, val in weights.items():
                if key in merged and isinstance(val, (int, float)) and not isinstance(val, bool):
                    merged[key] = max(0.0, float(val))
        if sum(merged.values()) <= 0:
            merged = dict(DEFAULT_VIRAL_WEIGHTS)
        self.weights = merged
        self.thresholds = {**DEFAULT_VIRAL_THRESHOLDS, **(thresholds or {})}

    def score(
        self,
        repo: dict[str, Any],
        *,
        velocity: VelocityReport | None = None,
        matched_categories: list[Category] | None = None,
        now: datetime | None = None,
    ) -> ViralScoreResult:
        ref_now = now or utc_now()
        stars = max(0, int(repo.get("stars", 0)))
        forks = max(0, int(repo.get("forks", 0)))
        open_issues = max(0, int(repo.get("open_issues", 0)))
        contributors = repo.get("contributors_count")
        release_count = repo.get("release_count")
        has_readme = repo.get("has_readme")

        created_dt = parse_iso(repo.get("repo_created_at"))
        pushed_dt = parse_iso(repo.get("repo_pushed_at"))
        release_dt = parse_iso(repo.get("latest_release_at"))

        age_days = (
            max(0.25, (ref_now - created_dt).total_seconds() / 86400.0) if created_dt else 365.0
        )
        pushed_days = (
            max(0.0, (ref_now - pushed_dt).total_seconds() / 86400.0) if pushed_dt else 180.0
        )

        # 1. Star growth velocity (35%) — age-normalized to avoid favoring old huge-star repos.
        est_spd = stars / age_days
        has_measured = velocity is not None and velocity.best_stars_per_day is not None
        measured_spd = velocity.best_stars_per_day if has_measured and velocity else None

        est_vel_norm = _log_norm(est_spd, 200.0)
        if has_measured and measured_spd is not None:
            meas_vel_norm = _log_norm(max(0.0, measured_spd), 200.0)
            # Blend measured velocity strongly (75%) with baseline estimated velocity (25%).
            c_star_vel = 0.75 * meas_vel_norm + 0.25 * est_vel_norm
            # Boost mildly for verified growth spikes / consistent growth; dampen decline.
            if velocity and velocity.classification == "growth_spike":
                c_star_vel = min(1.0, c_star_vel + 0.12)
            elif velocity and velocity.classification == "consistent_growth":
                c_star_vel = min(1.0, c_star_vel + 0.08)
            elif velocity and velocity.classification == "declining_activity":
                c_star_vel = max(0.0, c_star_vel * 0.7)
            basis = "measured_and_estimated"
        else:
            c_star_vel = est_vel_norm
            basis = "public_metadata_estimate"

        # 2. Recent activity (15%) — recent pushes, contributor activity, community engagement.
        if pushed_days <= 1:
            push_score = 1.0
        elif pushed_days <= 3:
            push_score = 0.9
        elif pushed_days <= 7:
            push_score = 0.78
        elif pushed_days <= 14:
            push_score = 0.65
        elif pushed_days <= 30:
            push_score = 0.5
        elif pushed_days <= 90:
            push_score = 0.28
        else:
            push_score = 0.05

        contrib_score = (
            _log_norm(max(0, int(contributors)), 30.0)
            if isinstance(contributors, int)
            else 0.35 * _log_norm(forks, 100.0)
        )
        # Healthy engagement ratio (forks + issues relative to stars, capped).
        engagement_ratio = (forks + open_issues) / max(10.0, float(stars))
        engagement_score = min(1.0, engagement_ratio / 0.25)
        c_recent_activity = 0.60 * push_score + 0.20 * contrib_score + 0.20 * engagement_score

        # 3. Fork growth (10%) — measured fork rate when available, else age-normalized fork velocity.
        est_fpd = forks / age_days
        if velocity is not None and velocity.best_forks_per_day is not None:
            c_fork_growth = 0.70 * _log_norm(max(0.0, velocity.best_forks_per_day), 30.0) + (
                0.30 * _log_norm(est_fpd, 30.0)
            )
        else:
            fork_ratio = forks / max(20.0, float(stars))
            c_fork_growth = 0.70 * _log_norm(est_fpd, 30.0) + 0.30 * min(1.0, fork_ratio / 0.2)

        # 4. Repository freshness (15%) — prevents legacy repos from dominating on raw star count.
        if age_days <= 3:
            c_freshness = 1.0
        elif age_days <= 14:
            c_freshness = 0.92
        elif age_days <= 30:
            c_freshness = 0.80
        elif age_days <= 90:
            c_freshness = 0.60
        elif age_days <= 180:
            c_freshness = 0.42
        elif age_days <= 365:
            c_freshness = 0.28
        else:
            c_freshness = max(0.08, 0.28 * math.exp(-(age_days - 365.0) / 1095.0))

        # 5. Documentation quality & repository completeness (10%).
        c_docs = 0.0
        if has_readme is True:
            c_docs += 0.35
        elif has_readme is None and int(repo.get("size_kb", 0)) >= 10:
            # Neutral partial credit only when README was not probed yet.
            c_docs += 0.15
        desc = (repo.get("description") or "").strip()
        if len(desc) >= 25:
            c_docs += 0.25
        elif desc:
            c_docs += 0.12
        if repo.get("topics"):
            c_docs += min(0.20, len(repo["topics"]) * 0.05)
        if repo.get("license_spdx") and repo.get("license_spdx") != "NOASSERTION":
            c_docs += 0.12
        if (repo.get("homepage") or "").strip().startswith(("https://", "http://")):
            c_docs += 0.08
        c_docs = min(1.0, c_docs)

        # 6. Release activity & frequency (10%).
        c_release = 0.0
        if release_dt is not None:
            rel_days = max(0.0, (ref_now - release_dt).total_seconds() / 86400.0)
            if rel_days <= 7:
                c_release = 0.80
            elif rel_days <= 30:
                c_release = 0.62
            elif rel_days <= 90:
                c_release = 0.40
            else:
                c_release = 0.20
        elif repo.get("latest_release_tag"):
            c_release = 0.30
        if isinstance(release_count, int) and release_count > 0:
            c_release = min(1.0, c_release + 0.20 * _log_norm(release_count, 10.0))

        # 7. Category relevance (5%).
        c_relevance = compute_category_relevance(repo, matched_categories or [])

        components = {
            "star_growth_velocity": c_star_vel,
            "recent_activity": c_recent_activity,
            "fork_growth": c_fork_growth,
            "repository_freshness": c_freshness,
            "documentation_quality": c_docs,
            "release_activity": c_release,
            "category_relevance": c_relevance,
        }

        weight_sum = sum(self.weights.values()) or 100.0
        raw_score = sum(components[k] * self.weights[k] for k in components) / weight_sum * 100.0
        final_score = max(0.0, min(100.0, round(raw_score, 2)))
        tier = classify_viral_score(final_score, self.thresholds)

        signals = {
            "age_days": round(age_days, 2),
            "pushed_days_ago": round(pushed_days, 2),
            "estimated_stars_per_day": round(est_spd, 3),
            "measured_stars_per_day": round(measured_spd, 3) if measured_spd is not None else None,
            "velocity_classification": velocity.classification if velocity else "insufficient_data",
            "has_readme": has_readme,
            "contributors_count": contributors,
            "release_count": release_count,
        }
        return ViralScoreResult(
            score=final_score,
            tier=tier,
            components=components,
            weights=dict(self.weights),
            basis=basis,
            signals=signals,
        )
