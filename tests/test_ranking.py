"""Tests for the transparent, configurable repository ranking engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from repoflux.categories import Category
from repoflux.ranking import RankingEngine, compute_measured_growth
from repoflux.utils import to_iso


def _repo(
    stars: int,
    age_days: int,
    *,
    forks: int = 10,
    pushed_days: int = 1,
    topics: list[str] | None = None,
    release_days: int | None = None,
) -> tuple[dict, datetime]:
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
    data = {
        "github_id": 1,
        "name": "tool",
        "description": "Useful tool",
        "stars": stars,
        "forks": forks,
        "size_kb": 100,
        "license_spdx": "MIT",
        "language": "Python",
        "topics": topics or ["osint"],
        "repo_created_at": to_iso(now - timedelta(days=age_days)),
        "repo_pushed_at": to_iso(now - timedelta(days=pushed_days)),
        "latest_release_at": to_iso(now - timedelta(days=release_days))
        if release_days is not None
        else None,
        "latest_release_tag": "v1.0.0" if release_days is not None else None,
    }
    return data, now


def test_measured_growth_never_fabricated_without_prior_observation() -> None:
    res = compute_measured_growth(500, None)
    assert res["has_prior_observation"] is False
    assert res["stars_gained"] is None
    assert res["measured_stars_per_day"] is None


def test_measured_growth_computed_accurately() -> None:
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
    prior = {"stars": 100, "observed_at": to_iso(now - timedelta(hours=6))}
    res = compute_measured_growth(125, prior, now=now)
    assert res["has_prior_observation"] is True
    assert res["stars_gained"] == 25
    assert res["hours_elapsed"] == 6.0
    assert res["measured_stars_per_day"] == 100.0


def test_ranking_distinguishes_measured_vs_estimated_and_rewards_growth() -> None:
    engine = RankingEngine()
    repo, now = _repo(stars=200, age_days=10, release_days=2)
    cat = Category(id="osint", name="OSINT", topics=["osint"])
    prior_flat = {"stars": 200, "observed_at": to_iso(now - timedelta(hours=6))}
    prior_boom = {"stars": 100, "observed_at": to_iso(now - timedelta(hours=6))}

    r_flat = engine.score(repo, prior_observation=prior_flat, matched_categories=[cat], now=now)
    r_boom = engine.score(repo, prior_observation=prior_boom, matched_categories=[cat], now=now)
    assert r_boom.total_score > r_flat.total_score
    assert r_boom.measured_growth["stars_gained"] == 100
    assert r_boom.estimated_popularity["basis"] == "public_metadata_estimate"


def test_ranking_weights_are_configurable() -> None:
    young, now = _repo(stars=80, age_days=2, forks=5)
    established, _ = _repo(stars=15000, age_days=1200, forks=2000)

    stars_heavy = RankingEngine(
        {"total_stars": 10.0, "forks": 5.0, "freshness": 0.1, "stars_velocity_estimated": 0.1}
    )
    fresh_heavy = RankingEngine(
        {"total_stars": 0.1, "forks": 0.1, "freshness": 10.0, "stars_velocity_estimated": 5.0}
    )

    assert (
        stars_heavy.score(established, now=now).total_score
        > stars_heavy.score(young, now=now).total_score
    )
    assert (
        fresh_heavy.score(young, now=now).total_score
        > fresh_heavy.score(established, now=now).total_score
    )
