"""Web Settings Center endpoints: ``/api/v1/settings/*``."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from repoflux.config import ConfigError, validate_config
from repoflux.security import GLOBAL_REDACTOR
from repoflux.utils import deep_merge
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import SettingsUpdateRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])

EDITABLE_SECTIONS = frozenset(
    {
        "application",
        "github",
        "discovery",
        "ranking",
        "hidden_gems",
        "quality_filter",
        "watchlist",
        "screenshot",
        "packaging",
        "telegram",
        "scheduler",
        "storage",
        "performance",
        "health",
        "service",
        "updates",
        "logging",
        "web",
        "monitoring",
        "analytics",
    }
)

RESTART_REQUIRED_KEYS: dict[str, set[str]] = {
    "web": {"host", "port", "expose_docs", "enabled"},
    "logging": {"level", "json_format"},
    "storage": {"repositories_dir", "packages_dir"},
}


@router.get("")
def get_settings(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    """Return validated configuration with ALL secrets stripped (masked flags only)."""
    return {
        "config": runtime.config.to_safe_dict(),
        "restart_required_keys": {k: sorted(v) for k, v in RESTART_REQUIRED_KEYS.items()},
    }


@router.put("")
def update_settings(
    payload: SettingsUpdateRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    current = runtime.config.data
    candidate = deepcopy(current)
    restart_needed: list[str] = []

    for section, patch in payload.sections.items():
        if section not in EDITABLE_SECTIONS:
            raise HTTPException(status_code=400, detail=f"Unknown or read-only section: {section}")
        if not isinstance(patch, dict):
            raise HTTPException(status_code=400, detail=f"Section '{section}' must be an object.")
        # Prevent enabling remote LAN access unless authentication is configured.
        if (
            section == "web"
            and patch.get("allow_remote_access") is True
            and not runtime.db.has_any_web_user()
        ):
            raise HTTPException(
                status_code=400,
                detail="Configure an administrator password before enabling remote LAN access.",
            )
        old_sec: dict[str, Any] = current.get(section, {})
        for key in RESTART_REQUIRED_KEYS.get(section, set()):
            if key in patch and patch[key] != old_sec.get(key):
                restart_needed.append(f"{section}.{key}")
        candidate[section] = deep_merge(old_sec, patch)

    try:
        validate_config(candidate)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    runtime.config_manager.save_config_dict(candidate)

    creds_changed = False
    if payload.github_token or payload.telegram_bot_token or payload.telegram_chat_id is not None:
        creds = deepcopy(runtime.config.credentials)
        if payload.github_token and payload.github_token.strip():
            creds.github_token = payload.github_token.strip()
            GLOBAL_REDACTOR.register(creds.github_token)
            creds_changed = True
        if payload.telegram_bot_token and payload.telegram_bot_token.strip():
            creds.telegram_bot_token = payload.telegram_bot_token.strip()
            GLOBAL_REDACTOR.register(creds.telegram_bot_token)
            creds_changed = True
        if payload.telegram_chat_id is not None and payload.telegram_chat_id.strip():
            creds.telegram_chat_id = payload.telegram_chat_id.strip()
            creds_changed = True
        if creds_changed:
            runtime.config_manager.save_credentials(creds)

    runtime.reload_config()
    runtime.events.emit(
        "config.changed",
        {"sections": sorted(payload.sections.keys()), "by": session.username},
    )
    runtime.db.record_web_audit(
        action="settings.updated",
        username=session.username,
        ip_address=client_ip(request),
        detail=f"sections={','.join(sorted(payload.sections.keys()))} creds={creds_changed}",
    )
    return {
        "saved": True,
        "restart_required": bool(restart_needed),
        "restart_fields": restart_needed,
        "config": runtime.config.to_safe_dict(),
    }
