"""RepoFlux — Automated GitHub repository discovery engine."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path

APP_NAME = "RepoFlux"
EDITION = "Professional Web Dashboard & Centralized Control"
BANNER_EDITION = "Professional Web Dashboard Edition"
TAGLINE = "Discover. Capture. Deliver. Repeat."
DEVELOPER = "Dinesh Pathro"
GITHUB_PROFILE = "https://github.com/mrdineshpathro"
GITHUB_REPO_SLUG = "mrdineshpathro/RepoFlux"
GITHUB_REPO_URL = "https://github.com/mrdineshpathro/RepoFlux"
INSTAGRAM_URL = "https://www.instagram.com/mr_dineshpatro"
SUPPORT_URL = "https://buymeacoffee.com/mrdineshpathro"
GITHUB_PAT_URL = "https://github.com/settings/personal-access-tokens/new"
TELEGRAM_BOTFATHER_URL = "https://t.me/BotFather"
DEFAULT_BOT_USERNAME = "PostRepo_bot"


def get_version() -> str:
    """Resolve the RepoFlux version dynamically from installed metadata or VERSION file."""
    candidates = [
        Path(__file__).resolve().parent.parent / "VERSION",
        Path(__file__).resolve().parent / "VERSION",
    ]
    for candidate in candidates:
        if candidate.is_file():
            raw = candidate.read_text(encoding="utf-8").strip()
            if raw:
                return raw.lstrip("v")
    try:
        return _pkg_version("repoflux").lstrip("v")
    except PackageNotFoundError:
        return "0.0.0+unknown"


__version__ = get_version()

__all__ = [
    "APP_NAME",
    "BANNER_EDITION",
    "DEFAULT_BOT_USERNAME",
    "DEVELOPER",
    "EDITION",
    "GITHUB_PAT_URL",
    "GITHUB_PROFILE",
    "GITHUB_REPO_SLUG",
    "GITHUB_REPO_URL",
    "INSTAGRAM_URL",
    "SUPPORT_URL",
    "TAGLINE",
    "TELEGRAM_BOTFATHER_URL",
    "__version__",
    "get_version",
]
