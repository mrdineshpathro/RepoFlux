"""Telegram Delivery Control Center: ``/api/v1/telegram/*``."""

from __future__ import annotations

from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from repoflux.config import ConfigError, validate_config
from repoflux.delivery.delivery_queue import DeliveryQueueManager
from repoflux.security import GLOBAL_REDACTOR
from repoflux.web.auth import AuthenticatedSession
from repoflux.web.dependencies import client_ip, get_runtime, require_auth, require_csrf
from repoflux.web.schemas import QueueRetryRequest, TelegramConfigUpdate, TelegramTestRequest
from repoflux.web.state import WebRuntime

router = APIRouter(prefix="/api/v1/telegram", tags=["telegram"])


@router.get("/status")
def telegram_status(
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    cfg = runtime.config
    counts = runtime.db.get_overview_counts()
    latest = runtime.db.get_latest_delivered()
    has_bot_token = bool(cfg.credentials.telegram_bot_token)
    has_chat_id = bool(cfg.credentials.telegram_chat_id)
    return {
        "enabled": bool(cfg.telegram.get("enabled", True)),
        "paused": runtime.db.get_state("delivery_paused", "false") == "true",
        "bot_username": cfg.credentials.telegram_bot_username,
        "bot_token_configured": has_bot_token,
        "bot_token_masked": "••••••••" if has_bot_token else "",
        "chat_id_configured": has_chat_id,
        "chat_id_masked": "••••••••" if has_chat_id else "",
        "delivery_mode": cfg.telegram.get("delivery_mode", "folder"),
        "send_link_separately": bool(cfg.telegram.get("send_link_separately", True)),
        "send_zip_archive": bool(cfg.telegram.get("send_zip_archive", True)),
        "send_individual_screenshots": bool(cfg.telegram.get("send_individual_screenshots", False)),
        "send_full_page_separately": bool(cfg.telegram.get("send_full_page_separately", False)),
        "reply_to_link": bool(cfg.telegram.get("reply_to_link", True)),
        "max_daily_deliveries": int(cfg.discovery.get("max_daily_deliveries", 40)),
        "delivered_today": runtime.db.count_delivered_today(),
        "total_delivered": int(counts.get("delivered", 0)),
        "pending": int(counts.get("pending_uploads", 0)),
        "failed": int(counts.get("failed_operations", 0)),
        "uncertain": int(counts.get("uncertain_deliveries", 0)),
        "last_delivered": latest,
        "last_rate_limit": runtime.db.get_state_json("telegram_rate_limit", None),
        "last_connection_test": runtime.db.get_state_json("telegram_last_test", None),
    }


@router.post("/test")
def test_telegram(
    payload: TelegramTestRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    cfg = runtime.config
    bot = runtime.make_telegram_bot()
    if bot is None:
        raise HTTPException(status_code=400, detail="Telegram bot token is not configured.")
    chat_id = cfg.credentials.telegram_chat_id.strip()
    if not chat_id:
        raise HTTPException(status_code=400, detail="Telegram chat ID is not configured.")
    try:
        res = bot.test_connection(chat_id, send_probe=payload.send_probe)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Telegram test failed: {exc}") from exc
    finally:
        if hasattr(bot, "close"):
            bot.close()
    runtime.db.set_state("telegram_last_test", {"ok": bool(res.get("ok", True))})
    runtime.db.record_web_audit(
        action="telegram.test", username=session.username, ip_address=client_ip(request)
    )
    return res


@router.put("/config")
def update_telegram_config(
    payload: TelegramConfigUpdate,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    data = deepcopy(runtime.config.data)
    tg = data["telegram"]
    for key in (
        "enabled",
        "delivery_mode",
        "send_link_separately",
        "send_zip_archive",
        "send_individual_screenshots",
        "send_full_page_separately",
        "reply_to_link",
    ):
        val = getattr(payload, key)
        if val is not None:
            tg[key] = val
    if payload.bot_username is not None and payload.bot_username.strip():
        tg["bot_username"] = payload.bot_username.strip().lstrip("@")
    if payload.max_daily_deliveries is not None:
        data["discovery"]["max_daily_deliveries"] = payload.max_daily_deliveries
    try:
        validate_config(data)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    runtime.config_manager.save_config_dict(data)

    if (
        payload.bot_token is not None
        or payload.chat_id is not None
        or payload.bot_username is not None
    ):
        creds = deepcopy(runtime.config.credentials)
        if payload.bot_token is not None and payload.bot_token.strip():
            creds.telegram_bot_token = payload.bot_token.strip()
            GLOBAL_REDACTOR.register(creds.telegram_bot_token)
        if payload.chat_id is not None and payload.chat_id.strip():
            creds.telegram_chat_id = payload.chat_id.strip()
        if payload.bot_username is not None and payload.bot_username.strip():
            creds.telegram_bot_username = payload.bot_username.strip().lstrip("@")
        runtime.config_manager.save_credentials(creds)

    runtime.reload_config()
    runtime.events.emit("config.changed", {"section": "telegram", "by": session.username})
    runtime.db.record_web_audit(
        action="telegram.config_updated",
        username=session.username,
        ip_address=client_ip(request),
        detail="credentials_updated=" + str(bool(payload.bot_token or payload.chat_id)),
    )
    return {"saved": True}


@router.post("/pause")
def pause_delivery(
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    runtime.db.set_state("delivery_paused", "true")
    runtime.events.emit("service.paused", {"scope": "telegram", "by": session.username})
    runtime.db.record_web_audit(
        action="telegram.paused", username=session.username, ip_address=client_ip(request)
    )
    return {"paused": True}


@router.post("/resume")
def resume_delivery(
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    runtime.db.set_state("delivery_paused", "false")
    runtime.events.emit("service.resumed", {"scope": "telegram", "by": session.username})
    runtime.db.record_web_audit(
        action="telegram.resumed", username=session.username, ip_address=client_ip(request)
    )
    return {"paused": False}


@router.post("/retry-failed")
def retry_failed_components(
    payload: QueueRetryRequest,
    request: Request,
    session: AuthenticatedSession = Depends(require_csrf),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    dqm = DeliveryQueueManager(runtime.config, runtime.db)
    count = dqm.requeue_failed(
        github_id=payload.github_id,
        include_uncertain=bool(payload.confirm_uncertain),
    )
    runtime.events.emit("queue.updated", {"action": "telegram_retry", "count": count})
    runtime.db.record_web_audit(
        action="telegram.retry_failed",
        username=session.username,
        target=str(payload.github_id or "all"),
        ip_address=client_ip(request),
        detail=f"requeued={count} include_uncertain={payload.confirm_uncertain}",
    )
    return {"requeued": count}


@router.get("/history")
def telegram_history(
    limit: int = Query(default=100, ge=1, le=500),
    _session: AuthenticatedSession = Depends(require_auth),  # noqa: B008
    runtime: WebRuntime = Depends(get_runtime),  # noqa: B008
) -> dict:
    return {
        "deliveries": runtime.db.list_delivery_history(limit=limit),
        "uploads": runtime.db.list_upload_history(limit=limit),
    }
