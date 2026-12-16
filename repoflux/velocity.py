"""Historical star velocity and growth-pattern tracking engine.

Computes measured deltas strictly from persisted SQLite observations over 6h, 12h,
24h, 48h, 7d, and 30d windows. Never fabricates missing historical observations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from repoflux.utils import parse_iso, to_iso, utc_now

VELOCITY_WINDOWS: tuple[tuple[str, float], ...] = (
    ("6h", 6.0),
    ("12h", 12.0),
    ("24h", 24.0),
    ("48h", 48.0),
    ("7d", 168.0),
    ("30d", 720.0),
)

# Minimum elapsed observation coverage ratio (e.g. >= 50% of window, at least 15 minutes)
# so short noisy intervals are never extrapolated into a 30-day claim.
MIN_WINDOW_COVERAGE = 0.5
MIN_ELAPSED_HOURS = 0.25


@dataclass(frozen=True)
class WindowDelta:
    """Measured star/fork/issue change over one historical window."""

    window: str
    window_hours: float
    sufficient: bool
    stars_delta: int | None = None
    forks_delta: int | None = None
    open_issues_delta: int | None = None
    hours_elapsed: float | None = None
    stars_per_hour: float | None = None
    stars_per_day: float | None = None
    baseline_observed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "window": self.window,
            "sufficient": self.sufficient,
            "stars_delta": self.stars_delta,
            "forks_delta": self.forks_delta,
            "open_issues_delta": self.open_issues_delta,
            "hours_elapsed": round(self.hours_elapsed, 3)
            if self.hours_elapsed is not None
            else None,
            "stars_per_hour": round(self.stars_per_hour, 4)
            if self.stars_per_hour is not None
            else None,
            "stars_per_day": round(self.stars_per_day, 3)
            if self.stars_per_day is not None
            else None,
            "baseline_observed_at": self.baseline_observed_at,
        }


@dataclass(frozen=True)
class VelocityReport:
    """Aggregated multi-window measured growth analysis for one repository."""

    github_id: int
    observation_count: int
    windows: dict[str, WindowDelta] = field(default_factory=dict)
    classification: str = "insufficient_data"
    best_stars_per_day: float | None = None
    best_forks_per_day: float | None = None
    latest_delta_stars: int | None = None
    latest_delta_forks: int | None = None
    latest_hours_elapsed: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "github_id": self.github_id,
            "observation_count": self.observation_count,
            "classification": self.classification,
            "best_stars_per_day": round(self.best_stars_per_day, 3)
            if self.best_stars_per_day is not None
            else None,
            "best_forks_per_day": round(self.best_forks_per_day, 3)
            if self.best_forks_per_day is not None
            else None,
            "latest_delta_stars": self.latest_delta_stars,
            "latest_delta_forks": self.latest_delta_forks,
            "latest_hours_elapsed": round(self.latest_hours_elapsed, 3)
            if self.latest_hours_elapsed is not None
            else None,
            "windows": {k: v.to_dict() for k, v in self.windows.items()},
        }


def analyze_observations(
    github_id: int,
    observations: list[dict[str, Any]],
    *,
    current_stars: int | None = None,
    current_forks: int | None = None,
    current_open_issues: int | None = None,
    repo_created_at: str | None = None,
    repo_pushed_at: str | None = None,
    now: datetime | None = None,
) -> VelocityReport:
    """Compute measured multi-window velocity and classify trend pattern.

    ``observations`` may be in any order; entries with invalid timestamps are ignored.
    If ``current_stars`` is passed, it acts as the latest reference point at ``now``.
    """
    ref_now = now or utc_now()
    parsed: list[tuple[datetime, dict[str, Any]]] = []
    for obs in observations:
        dt = parse_iso(obs.get("observed_at"))
        if dt is not None and dt <= ref_now + timedelta(minutes=5):
            parsed.append((dt, obs))
    parsed.sort(key=lambda item: item[0])

    if not parsed and current_stars is None:
        return VelocityReport(
            github_id=github_id,
            observation_count=0,
            windows={name: WindowDelta(name, hrs, False) for name, hrs in VELOCITY_WINDOWS},
            classification="insufficient_data",
        )

    if current_stars is not None:
        end_dt = ref_now
        end_stars = int(current_stars)
        end_forks = int(current_forks or 0)
        end_issues = int(current_open_issues or 0)
    else:
        end_dt, last_obs = parsed[-1]
        end_stars = int(last_obs.get("stars", 0))
        end_forks = int(last_obs.get("forks", 0))
        end_issues = int(last_obs.get("open_issues", 0))
        parsed = parsed[:-1]

    # Exclude points taken essentially simultaneously with the reference point.
    prior_points = [(dt, obs) for dt, obs in parsed if (end_dt - dt).total_seconds() >= 60.0]

    latest_ds: int | None = None
    latest_df: int | None = None
    latest_hrs: float | None = None
    if prior_points:
        p_dt, p_obs = prior_points[-1]
        latest_hrs = max(0.0, (end_dt - p_dt).total_seconds() / 3600.0)
        latest_ds = end_stars - int(p_obs.get("stars", 0))
        latest_df = end_forks - int(p_obs.get("forks", 0))

    windows: dict[str, WindowDelta] = {}
    for name, hrs in VELOCITY_WINDOWS:
        min_req = max(MIN_ELAPSED_HOURS, hrs * MIN_WINDOW_COVERAGE)
        max_allow = hrs * 1.5
        target_dt = end_dt - timedelta(hours=hrs)
        # Pick the observation closest to target_dt within the acceptable coverage band.
        candidates: list[tuple[float, datetime, dict[str, Any]]] = []
        for dt, obs in prior_points:
            elapsed = (end_dt - dt).total_seconds() / 3600.0
            if min_req <= elapsed <= max_allow:
                diff = abs((dt - target_dt).total_seconds())
                candidates.append((diff, dt, obs))
        if not candidates:
            windows[name] = WindowDelta(name, hrs, False)
            continue
        candidates.sort(key=lambda c: c[0])
        _, b_dt, b_obs = candidates[0]
        elapsed = (end_dt - b_dt).total_seconds() / 3600.0
        ds = end_stars - int(b_obs.get("stars", 0))
        df = end_forks - int(b_obs.get("forks", 0))
        di = end_issues - int(b_obs.get("open_issues", 0))
        sph = ds / elapsed
        spd = sph * 24.0
        windows[name] = WindowDelta(
            window=name,
            window_hours=hrs,
            sufficient=True,
            stars_delta=ds,
            forks_delta=df,
            open_issues_delta=di,
            hours_elapsed=elapsed,
            stars_per_hour=sph,
            stars_per_day=spd,
            baseline_observed_at=to_iso(b_dt),
        )

    best_spd: float | None = None
    best_fpd: float | None = None
    for pref in ("24h", "12h", "6h", "48h", "7d", "30d"):
        wd = windows[pref]
        if wd.sufficient and wd.stars_per_day is not None:
            best_spd = wd.stars_per_day
            if wd.forks_delta is not None and wd.hours_elapsed and wd.hours_elapsed > 0:
                best_fpd = (wd.forks_delta / wd.hours_elapsed) * 24.0
            break
    if (
        best_spd is None
        and latest_hrs is not None
        and latest_hrs >= MIN_ELAPSED_HOURS
        and latest_ds is not None
    ):
        best_spd = (latest_ds / latest_hrs) * 24.0
        if latest_df is not None:
            best_fpd = (latest_df / latest_hrs) * 24.0

    classification = _classify_pattern(
        windows=windows,
        best_spd=best_spd,
        prior_points=prior_points,
        end_stars=end_stars,
        repo_created_at=repo_created_at,
        repo_pushed_at=repo_pushed_at,
        ref_now=ref_now,
    )

    return VelocityReport(
        github_id=github_id,
        observation_count=len(observations),
        windows=windows,
        classification=classification,
        best_stars_per_day=best_spd,
        best_forks_per_day=best_fpd,
        latest_delta_stars=latest_ds,
        latest_delta_forks=latest_df,
        latest_hours_elapsed=latest_hrs,
    )


def _classify_pattern(
    *,
    windows: dict[str, WindowDelta],
    best_spd: float | None,
    prior_points: list[tuple[datetime, dict[str, Any]]],
    end_stars: int,
    repo_created_at: str | None,
    repo_pushed_at: str | None,
    ref_now: datetime,
) -> str:
    created_dt = parse_iso(repo_created_at)
    pushed_dt = parse_iso(repo_pushed_at)
    age_days = (ref_now - created_dt).total_seconds() / 86400.0 if created_dt else None
    pushed_days = (ref_now - pushed_dt).total_seconds() / 86400.0 if pushed_dt else None

    if not prior_points or best_spd is None:
        if age_days is not None and age_days <= 14 and end_stars >= 15:
            return "newly_emerging"
        return "insufficient_data"

    short_rate = (
        windows["6h"].stars_per_day
        if windows["6h"].sufficient
        else (windows["12h"].stars_per_day if windows["12h"].sufficient else None)
    )
    long_rate = (
        windows["7d"].stars_per_day
        if windows["7d"].sufficient
        else (
            windows["48h"].stars_per_day
            if windows["48h"].sufficient
            else (windows["24h"].stars_per_day if windows["24h"].sufficient else None)
        )
    )

    # Sudden spike: short-term rate >= 3x long-term rate with meaningful gain.
    if (
        short_rate is not None
        and long_rate is not None
        and short_rate >= 30.0
        and short_rate >= max(25.0, long_rate * 3.0)
    ):
        return "growth_spike"

    if best_spd >= 50.0:
        return "rapid_growth"

    # Consistent growth: at least 3 positive consecutive intervals.
    if len(prior_points) >= 2:
        series = [int(obs.get("stars", 0)) for _, obs in prior_points[-4:]] + [end_stars]
        diffs = [series[i + 1] - series[i] for i in range(len(series) - 1)]
        if len(diffs) >= 2 and all(d > 0 for d in diffs):
            return "consistent_growth"

    if best_spd < 0 or (
        short_rate is not None
        and long_rate is not None
        and long_rate >= 10.0
        and short_rate <= long_rate * 0.25
    ):
        return "declining_activity"

    if pushed_days is not None and pushed_days > 180 and best_spd < 1.0:
        return "declining_activity"

    if age_days is not None and age_days <= 14 and best_spd >= 5.0:
        return "newly_emerging"

    if best_spd >= 1.0:
        return "steady_growth"
    return "steady"


class StarVelocityTracker:
    """Database-backed helper for computing velocity and enforcing observation retention."""

    def __init__(self, db: Any) -> None:
        self.db = db

    def analyze(
        self,
        github_id: int,
        *,
        current_stars: int | None = None,
        current_forks: int | None = None,
        current_open_issues: int | None = None,
        repo_created_at: str | None = None,
        repo_pushed_at: str | None = None,
        now: datetime | None = None,
    ) -> VelocityReport:
        obs = self.db.get_observations(github_id, limit=250)
        return analyze_observations(
            github_id,
            obs,
            current_stars=current_stars,
            current_forks=current_forks,
            current_open_issues=current_open_issues,
            repo_created_at=repo_created_at,
            repo_pushed_at=repo_pushed_at,
            now=now,
        )

    def prune_old(self, retention_days: int = 90) -> int:
        if hasattr(self.db, "prune_old_observations"):
            return int(self.db.prune_old_observations(retention_days))
        return 0
