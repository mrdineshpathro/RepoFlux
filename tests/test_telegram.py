"""Tests for Telegram delivery, uncertain outcomes, rate limits, and remote command auth."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests
from repoflux.config import ConfigManager, RepoFluxConfig
from repoflux.database import Database
from repoflux.telegram_bot import TelegramAuthError, TelegramBot
from repoflux.telegram_commands import TelegramCommandHandler

from tests.conftest import FakeResponse, make_test_png


class FakeTgSession:
    def __init__(self, handler: Any) -> None:
        self.calls: list[dict[str, Any]] = []
        self._handler = handler

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, "kwargs": kwargs})
        res = self._handler(url, kwargs)
        if isinstance(res, Exception):
            raise res
        return res

    def close(self) -> None:
        pass


def test_verify_bot_and_invalid_token() -> None:
    bot = TelegramBot(
        "123456789:SecretTokenABCDEFGHIJKLMNOPQRSTUVWXYZ12",
        session=FakeTgSession(
            lambda _u, _k: FakeResponse(
                200, {"ok": True, "result": {"id": 1, "username": "PostRepo_bot"}}
            )
        ),  # type: ignore[arg-type]
    )
    info = bot.verify_bot()
    assert info["username"] == "PostRepo_bot"

    bad = TelegramBot(
        "123456789:BadSecretTokenABCDEFGHIJKLMNOPQRSTUVWXYZ",
        session=FakeTgSession(
            lambda _u, _k: FakeResponse(401, {"ok": False, "description": "Unauthorized"})
        ),  # type: ignore[arg-type]
    )
    with pytest.raises(TelegramAuthError) as exc_info:
        bad.verify_bot()
    assert "BadSecretToken" not in str(exc_info.value)


def test_send_repository_sends_only_screenshot_and_canonical_url(tmp_path: Path) -> None:
    png = tmp_path / "screenshot.png"
    png.write_bytes(make_test_png(120, 200))
    sess = FakeTgSession(
        lambda _u, _k: FakeResponse(200, {"ok": True, "result": {"message_id": 555}})
    )
    bot = TelegramBot("123456789:SecretTokenABCDEFGHIJKLMNOPQRSTUVWXYZ12", session=sess)  # type: ignore[arg-type]

    res = bot.send_repository(
        "987654321", png, "https://github.com/alice/tool", send_as_document=True
    )
    assert res.outcome == "delivered"
    assert res.message_id == 555
    call = sess.calls[0]
    assert call["url"].endswith("/sendDocument")
    # Caption must be strictly the canonical GitHub URL — no hashtags, emojis, or extra text.
    assert call["kwargs"]["data"] == {
        "chat_id": "987654321",
        "caption": "https://github.com/alice/tool",
    }
    assert "document" in call["kwargs"]["files"]

    res_photo = bot.send_repository(
        "987654321", png, "https://github.com/alice/tool", send_as_document=False
    )
    assert res_photo.outcome == "delivered"
    assert sess.calls[1]["url"].endswith("/sendPhoto")


def test_send_repository_rate_limit_and_uncertain_vs_presend(tmp_path: Path) -> None:
    png = tmp_path / "screenshot.png"
    png.write_bytes(make_test_png(120, 200))

    token = "123456789:SuperSecretBotToken1234567890ABCDEFGHI"
    bot_429 = TelegramBot(
        token,
        session=FakeTgSession(
            lambda _u, _k: FakeResponse(429, {"ok": False, "parameters": {"retry_after": 17}})
        ),  # type: ignore[arg-type]
    )
    r429 = bot_429.send_repository("1", png, "https://github.com/alice/tool")
    assert r429.outcome == "rate_limited" and r429.retry_after == 17

    bot_read_to = TelegramBot(
        token,
        session=FakeTgSession(
            lambda _u, _k: requests.exceptions.ReadTimeout(
                f"https://api.telegram.org/bot{token}/sendDocument timed out"
            )
        ),  # type: ignore[arg-type]
    )
    r_unc = bot_read_to.send_repository("1", png, "https://github.com/alice/tool")
    assert r_unc.outcome == "uncertain"
    assert r_unc.retryable is False
    assert "SuperSecretBotToken" not in (r_unc.error or "")

    bot_conn_to = TelegramBot(
        token,
        session=FakeTgSession(
            lambda _u, _k: requests.exceptions.ConnectTimeout("connect timed out")
        ),  # type: ignore[arg-type]
    )
    r_fail = bot_conn_to.send_repository("1", png, "https://github.com/alice/tool")
    assert r_fail.outcome == "failed" and r_fail.retryable is True


def test_remote_commands_authorization_and_dispatch(
    config: RepoFluxConfig, config_manager: ConfigManager, db: Database
) -> None:
    scan_flag = {"called": False}
    handler = TelegramCommandHandler(
        config,
        config_manager,
        db,
        on_scan_requested=lambda: scan_flag.__setitem__("called", True),
        update_checker=lambda: {
            "current_version": "1.0.0",
            "latest_version": "1.0.0",
            "channel": "stable",
            "update_available": False,
        },
    )

    def make_upd(
        chat_id: int, user_id: int, text: str, chat_type: str = "private", is_bot: bool = False
    ) -> dict[str, Any]:
        return {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "chat": {"id": chat_id, "type": chat_type},
                "from": {"id": user_id, "is_bot": is_bot},
                "text": text,
            },
        }

    # Unauthorized chat, unauthorized user, bot sender, and wrong bot mention must be rejected.
    assert handler.handle_update(make_upd(111111, 987654321, "/status")) is None
    assert handler.handle_update(make_upd(987654321, 111111, "/status")) is None
    assert handler.handle_update(make_upd(987654321, 987654321, "/status", is_bot=True)) is None
    assert handler.handle_update(make_upd(987654321, 987654321, "/status@OtherBot")) is None

    # Group chat without explicit authorized_user_ids must be rejected.
    config.credentials.telegram_authorized_user_ids = []
    config.telegram["authorized_user_ids"] = []
    assert (
        handler.handle_update(make_upd(987654321, 987654321, "/status", chat_type="group")) is None
    )
    config.credentials.telegram_authorized_user_ids = ["987654321"]

    # Authorized commands must all respond without leaking secrets.
    for cmd in (
        "/start",
        "/help",
        "/status",
        "/scan",
        "/pause",
        "/resume",
        "/stats",
        "/latest",
        "/categories",
        "/interval",
        "/interval 3h",
        "/limit",
        "/limit 8",
        "/queue",
        "/health",
        "/storage",
        "/version",
        "/checkupdate",
        "/status@PostRepo_bot",
    ):
        res = handler.handle_update(make_upd(987654321, 987654321, cmd))
        assert res is not None, f"No response for {cmd}"
        _, _, reply = res
        assert "ghp_TestToken" not in reply
        assert "AABBCCDDEE" not in reply

    assert scan_flag["called"] is True
    assert config_manager.get_value("discovery.scan_interval_seconds") == 10800
    assert config_manager.get_value("discovery.max_repositories_per_scan") == 8
