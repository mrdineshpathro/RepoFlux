"""Versioned ``/api/v1`` REST routers and HTML page router for RepoFlux Web."""

from __future__ import annotations

from repoflux.web.routes import (
    analytics,
    auth,
    backups,
    discovery,
    events,
    favorites,
    logs,
    packages,
    pages,
    queue,
    repositories,
    scheduler,
    screenshots,
    settings,
    status,
    system,
    telegram,
    updates,
    watchlists,
)

API_ROUTERS = (
    auth.router,
    status.router,
    discovery.router,
    repositories.router,
    screenshots.router,
    packages.router,
    telegram.router,
    queue.router,
    analytics.router,
    watchlists.router,
    favorites.router,
    scheduler.router,
    system.router,
    logs.router,
    settings.router,
    backups.router,
    updates.router,
    events.router,
)

__all__ = ["API_ROUTERS", "pages"]
