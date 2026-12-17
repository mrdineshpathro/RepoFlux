"""Official Telegram Bot API delivery client.

Repository notifications strictly include ONLY the genuine GitHub screenshot and the
original clickable GitHub repository URL — no promotional text, descriptions, or hashtags.

Handles ambiguous network failures (such as read timeouts after upload begins) by
reporting ``outcome='uncertain'`` so callers avoid blind duplicate resends.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from repoflux.logger import get_logger
from repoflux.screenshot import PNG_SIGNATURE
from repoflux.security import GLOBAL_REDACTOR, SecurityError, redact_text, validate_github_repo_url

log = get_logger("telegram")

TELEGRAM_API_BASE = "https://api.telegram.org"


class TelegramError(RuntimeError):
    """Base error for Telegram Bot API failures."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(redact_text(message))
        self.status_code = status_code


class TelegramAuthError(TelegramError):
    """Raised when the Telegram bot token is invalid or rejected."""


@dataclass(frozen=True)
class TelegramDeliveryResult:
    """Structured outcome for a single repository delivery attempt."""

    outcome: str  # "delivered" | "uncertain" | "rate_limited" | "failed"
    message_id: int | None = None
    retry_after: int | None = None
    http_status: int | None = None
    retryable: bool = True
    error: str | None = None
    message_ids: tuple[int, ...] = ()
    bytes_sent: int = 0

    @property
    def success(self) -> bool:
        return self.outcome == "delivered"

    @property
    def delivery_uncertain(self) -> bool:
        return self.outcome == "uncertain"


def _is_pre_send_network_error(exc: requests.exceptions.RequestException) -> bool:
    """Return True only when the error reliably occurred before request transmission."""
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if isinstance(exc, (requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError)):
        return False
    msg = str(exc).lower()
    pre_send_markers = (
        "name or service not known",
        "temporary failure in name resolution",
        "failed to resolve",
        "nodename nor servname",
        "getaddrinfo failed",
        "connection refused",
        "network is unreachable",
        "no route to host",
        "failed to establish a new connection",
    )
    return any(marker in msg for marker in pre_send_markers)


class TelegramBot:
    """Thin HTTPS client for the official Telegram Bot API."""

    def __init__(
        self,
        token: str,
        *,
        api_base: str = TELEGRAM_API_BASE,
        timeout_seconds: int = 45,
        session: requests.Session | None = None,
    ) -> None:
        self.token = token.strip()
        if self.token:
            GLOBAL_REDACTOR.register(self.token)
        self.api_base = api_base.rstrip("/")
        self.timeout_seconds = int(timeout_seconds)
        self._owns_session = session is None
        self.session = session or requests.Session()

    def close(self) -> None:
        if self._owns_session:
            self.session.close()

    def __enter__(self) -> TelegramBot:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _endpoint(self, method: str) -> str:
        if not self.token:
            raise TelegramAuthError("TELEGRAM_BOT_TOKEN is not configured.", status_code=401)
        return f"{self.api_base}/bot{self.token}/{method}"

    def _post_json(
        self, method: str, payload: dict[str, Any], *, timeout: int | None = None
    ) -> dict[str, Any]:
        url = self._endpoint(method)
        read_timeout = int(timeout or self.timeout_seconds)
        try:
            resp = self.session.post(
                url,
                json=payload,
                timeout=(min(10, read_timeout), read_timeout),
                verify=True,
            )
        except requests.exceptions.RequestException as exc:
            raise TelegramError(
                f"Telegram {method} network error: {redact_text(str(exc))}"
            ) from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise TelegramError(
                f"Telegram {method} returned non-JSON HTTP {resp.status_code}.",
                status_code=resp.status_code,
            ) from exc

        if resp.status_code == 401 or (resp.status_code == 404 and method == "getMe"):
            raise TelegramAuthError(
                f"Invalid Telegram bot token: {data.get('description', 'Unauthorized')}",
                status_code=resp.status_code,
            )
        if not data.get("ok"):
            raise TelegramError(
                f"Telegram {method} failed (HTTP {resp.status_code}): {data.get('description', 'Unknown error')}",
                status_code=resp.status_code,
            )
        return data

    def verify_bot(self) -> dict[str, Any]:
        """Validate the bot token via ``getMe``."""
        data = self._post_json("getMe", {})
        return dict(data.get("result") or {})

    def verify_chat(self, chat_id: str | int) -> dict[str, Any]:
        """Verify that the bot can reach the target chat via ``getChat``."""
        data = self._post_json("getChat", {"chat_id": str(chat_id).strip()})
        return dict(data.get("result") or {})

    def test_connection(
        self, chat_id: str | int | None = None, *, send_probe: bool = False
    ) -> dict[str, Any]:
        """Verify bot token, optional chat access, and optional explicit probe message."""
        bot_info = self.verify_bot()
        result: dict[str, Any] = {
            "bot_id": bot_info.get("id"),
            "bot_username": bot_info.get("username"),
            "bot_first_name": bot_info.get("first_name"),
            "chat_verified": False,
            "chat_type": None,
            "probe_sent": False,
        }
        if chat_id is not None and str(chat_id).strip():
            chat_info = self.verify_chat(chat_id)
            result["chat_verified"] = True
            result["chat_type"] = chat_info.get("type")
            if send_probe:
                msg = self.send_text(str(chat_id).strip(), "RepoFlux connection test succeeded.")
                result["probe_sent"] = True
                result["probe_message_id"] = msg.get("message_id")
        return result

    def send_text(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        """Send a plain-text status/command reply to an authorized Telegram chat."""
        payload: dict[str, Any] = {
            "chat_id": str(chat_id).strip(),
            "text": text[:4096],
            "disable_web_page_preview": True,
        }
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = int(reply_to_message_id)
        data = self._post_json("sendMessage", payload)
        return dict(data.get("result") or {})

    def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 10,
        limit: int = 20,
        include_callbacks: bool = True,
    ) -> list[dict[str, Any]]:
        """Poll for incoming Telegram updates (messages and optional inline button callbacks)."""
        allowed = ["message", "callback_query"] if include_callbacks else ["message"]
        payload: dict[str, Any] = {
            "timeout": max(0, int(timeout)),
            "limit": max(1, min(100, int(limit))),
            "allowed_updates": allowed,
        }
        if offset is not None:
            payload["offset"] = int(offset)
        data = self._post_json("getUpdates", payload, timeout=max(15, int(timeout) + 15))
        updates = data.get("result", [])
        return list(updates) if isinstance(updates, list) else []

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> None:
        """Acknowledge an inline keyboard button press."""
        payload: dict[str, Any] = {
            "callback_query_id": str(callback_query_id),
            "show_alert": bool(show_alert),
        }
        if text:
            payload["text"] = text[:200]
        self._post_json("answerCallbackQuery", payload)

    @staticmethod
    def build_repository_keyboard(github_id: int, repo_url: str) -> dict[str, Any]:
        """Build the optional v1.1.0 inline button keyboard for a delivered repository."""
        gid = int(github_id)
        return {
            "inline_keyboard": [
                [{"text": "Open Repository", "url": repo_url}],
                [
                    {"text": "Save to Favorites", "callback_data": f"rf:fav:{gid}"},
                    {"text": "Add to Watchlist", "callback_data": f"rf:watch:{gid}"},
                ],
                [
                    {"text": "Block Repository", "callback_data": f"rf:block:{gid}"},
                    {"text": "Pause Discovery", "callback_data": "rf:pause"},
                ],
                [{"text": "View Status", "callback_data": "rf:status"}],
            ]
        }

    def send_repository(
        self,
        chat_id: str | int,
        screenshot_path: Path | str,
        repo_url: str,
        *,
        send_as_document: bool = True,
        inline_buttons: bool = False,
        github_id: int | None = None,
    ) -> TelegramDeliveryResult:
        """Send ONLY the repository's genuine PNG screenshot and canonical GitHub URL."""
        if not self.token:
            return TelegramDeliveryResult(
                "failed", http_status=401, retryable=False, error="Missing TELEGRAM_BOT_TOKEN."
            )
        target_chat = str(chat_id).strip()
        if not target_chat:
            return TelegramDeliveryResult(
                "failed", retryable=False, error="Missing TELEGRAM_CHAT_ID."
            )
        try:
            canonical_url = validate_github_repo_url(repo_url)
        except SecurityError as exc:
            return TelegramDeliveryResult("failed", retryable=False, error=str(exc))

        fp = Path(screenshot_path)
        if not fp.is_file():
            return TelegramDeliveryResult(
                "failed", retryable=True, error=f"Screenshot missing: {fp}"
            )
        with fp.open("rb") as fh:
            if fh.read(8) != PNG_SIGNATURE:
                return TelegramDeliveryResult(
                    "failed", retryable=False, error="Screenshot file is not a valid PNG."
                )

        method = "sendDocument" if send_as_document else "sendPhoto"
        field_name = "document" if send_as_document else "photo"
        url = self._endpoint(method)

        try:
            with fp.open("rb") as fh:
                files = {field_name: ("screenshot.png", fh, "image/png")}
                # Strict contract: caption contains ONLY the original GitHub repository URL.
                form = {"chat_id": target_chat, "caption": canonical_url}
                if inline_buttons and github_id is not None:
                    import json as _json

                    form["reply_markup"] = _json.dumps(
                        self.build_repository_keyboard(int(github_id), canonical_url),
                        separators=(",", ":"),
                    )
                resp = self.session.post(
                    url,
                    data=form,
                    files=files,
                    timeout=(min(10, self.timeout_seconds), self.timeout_seconds),
                    verify=True,
                )
        except requests.exceptions.RequestException as exc:
            clean_err = redact_text(str(exc))
            if _is_pre_send_network_error(exc):
                return TelegramDeliveryResult(
                    "failed", retryable=True, error=f"Network error before send: {clean_err}"
                )
            return TelegramDeliveryResult(
                "uncertain",
                retryable=False,
                error=f"Ambiguous Telegram delivery outcome (connection interrupted after send): {clean_err}",
            )

        try:
            data = resp.json()
        except ValueError:
            if resp.status_code >= 500:
                return TelegramDeliveryResult(
                    "uncertain",
                    http_status=resp.status_code,
                    retryable=False,
                    error=f"Telegram returned non-JSON HTTP {resp.status_code}; delivery state is uncertain.",
                )
            return TelegramDeliveryResult(
                "failed",
                http_status=resp.status_code,
                retryable=resp.status_code >= 500,
                error=f"Telegram returned non-JSON HTTP {resp.status_code}.",
            )

        if resp.status_code == 200 and data.get("ok"):
            msg = data.get("result") or {}
            msg_id = msg.get("message_id")
            return TelegramDeliveryResult(
                outcome="delivered",
                message_id=int(msg_id) if msg_id is not None else None,
                http_status=200,
                retryable=False,
            )

        if resp.status_code == 429:
            retry_after = int((data.get("parameters") or {}).get("retry_after", 30))
            return TelegramDeliveryResult(
                outcome="rate_limited",
                retry_after=max(1, retry_after),
                http_status=429,
                retryable=True,
                error=f"Telegram flood limit: retry after {retry_after}s.",
            )

        desc = redact_text(str(data.get("description", "Unknown Telegram error")))
        if resp.status_code in {400, 401, 403, 404}:
            return TelegramDeliveryResult(
                outcome="failed",
                http_status=resp.status_code,
                retryable=False,
                error=f"Telegram HTTP {resp.status_code}: {desc}",
            )
        if resp.status_code >= 500:
            # 502/504 can occasionally occur after Telegram already queued the message.
            outcome = "uncertain" if resp.status_code in {502, 504} else "failed"
            return TelegramDeliveryResult(
                outcome=outcome,
                http_status=resp.status_code,
                retryable=outcome == "failed",
                error=f"Telegram HTTP {resp.status_code}: {desc}",
            )
        return TelegramDeliveryResult(
            outcome="failed",
            http_status=resp.status_code,
            retryable=True,
            error=f"Telegram HTTP {resp.status_code}: {desc}",
        )

    def _parse_delivery_response(
        self, resp: requests.Response, *, bytes_sent: int = 0
    ) -> TelegramDeliveryResult:
        try:
            data = resp.json()
        except ValueError:
            if resp.status_code >= 500:
                return TelegramDeliveryResult(
                    "uncertain",
                    http_status=resp.status_code,
                    retryable=False,
                    error=f"Telegram returned non-JSON HTTP {resp.status_code}; delivery state is uncertain.",
                )
            return TelegramDeliveryResult(
                "failed",
                http_status=resp.status_code,
                retryable=False,
                error=f"Telegram returned non-JSON HTTP {resp.status_code}.",
            )

        if resp.status_code == 200 and data.get("ok"):
            res = data.get("result")
            if isinstance(res, list):
                ids = tuple(
                    int(item["message_id"])
                    for item in res
                    if isinstance(item, dict) and item.get("message_id") is not None
                )
                return TelegramDeliveryResult(
                    outcome="delivered",
                    message_id=ids[0] if ids else None,
                    message_ids=ids,
                    http_status=200,
                    retryable=False,
                    bytes_sent=bytes_sent,
                )
            msg_id = res.get("message_id") if isinstance(res, dict) else None
            return TelegramDeliveryResult(
                outcome="delivered",
                message_id=int(msg_id) if msg_id is not None else None,
                http_status=200,
                retryable=False,
                bytes_sent=bytes_sent,
            )

        if resp.status_code == 429:
            retry_after = int((data.get("parameters") or {}).get("retry_after", 30))
            return TelegramDeliveryResult(
                outcome="rate_limited",
                retry_after=max(1, retry_after),
                http_status=429,
                retryable=True,
                error=f"Telegram flood limit: retry after {retry_after}s.",
            )

        desc = redact_text(str(data.get("description", "Unknown Telegram error")))
        if resp.status_code in {400, 401, 403, 404}:
            return TelegramDeliveryResult(
                outcome="failed",
                http_status=resp.status_code,
                retryable=False,
                error=f"Telegram HTTP {resp.status_code}: {desc}",
            )
        if resp.status_code >= 500:
            outcome = "uncertain" if resp.status_code in {502, 504} else "failed"
            return TelegramDeliveryResult(
                outcome=outcome,
                http_status=resp.status_code,
                retryable=outcome == "failed",
                error=f"Telegram HTTP {resp.status_code}: {desc}",
            )
        return TelegramDeliveryResult(
            outcome="failed",
            http_status=resp.status_code,
            retryable=True,
            error=f"Telegram HTTP {resp.status_code}: {desc}",
        )

    def _handle_send_exception(
        self, exc: requests.exceptions.RequestException
    ) -> TelegramDeliveryResult:
        clean_err = redact_text(str(exc))
        if _is_pre_send_network_error(exc):
            return TelegramDeliveryResult(
                "failed", retryable=True, error=f"Network error before send: {clean_err}"
            )
        return TelegramDeliveryResult(
            "uncertain",
            retryable=False,
            error=f"Ambiguous Telegram delivery outcome (connection interrupted after send): {clean_err}",
        )

    def send_repository_link(
        self,
        repo_url: str,
        *,
        chat_id: str | int | None = None,
        disable_web_page_preview: bool = True,
        protect_content: bool = False,
    ) -> TelegramDeliveryResult:
        """Send Message 1 of Smart Folder Delivery V3: strictly the canonical GitHub URL only."""
        canonical = validate_github_repo_url(repo_url)
        target_chat = str(chat_id or getattr(self, "chat_id", "") or "").strip()
        if not target_chat:
            return TelegramDeliveryResult(
                "failed", retryable=False, error="Missing Telegram chat_id."
            )
        payload: dict[str, Any] = {
            "chat_id": target_chat,
            "text": canonical,
            "disable_web_page_preview": bool(disable_web_page_preview),
        }
        if protect_content:
            payload["protect_content"] = True
        try:
            resp = self.session.post(
                self._endpoint("sendMessage"),
                json=payload,
                timeout=(min(10, self.timeout_seconds), self.timeout_seconds),
                verify=True,
            )
        except requests.exceptions.RequestException as exc:
            return self._handle_send_exception(exc)
        return self._parse_delivery_response(resp, bytes_sent=len(canonical.encode("utf-8")))

    def send_document(
        self,
        file_path: Path | str,
        *,
        chat_id: str | int | None = None,
        reply_to_message_id: int | None = None,
        protect_content: bool = False,
        mime_type: str = "application/octet-stream",
        timeout: int | None = None,
    ) -> TelegramDeliveryResult:
        """Upload a ZIP archive or PNG screenshot as an uncompressed Telegram document (no caption)."""
        fp = Path(file_path)
        if not fp.is_file():
            return TelegramDeliveryResult("failed", retryable=False, error=f"File not found: {fp}")
        target_chat = str(chat_id or getattr(self, "chat_id", "") or "").strip()
        if not target_chat:
            return TelegramDeliveryResult(
                "failed", retryable=False, error="Missing Telegram chat_id."
            )
        fsize = fp.stat().st_size
        form: dict[str, Any] = {"chat_id": target_chat}
        if reply_to_message_id is not None:
            form["reply_to_message_id"] = str(int(reply_to_message_id))
            form["allow_sending_without_reply"] = "true"
        if protect_content:
            form["protect_content"] = "true"
        read_timeout = int(timeout or max(self.timeout_seconds, 120))
        try:
            with open(fp, "rb") as fh:
                resp = self.session.post(
                    self._endpoint("sendDocument"),
                    data=form,
                    files={"document": (fp.name, fh, mime_type)},
                    timeout=(min(15, read_timeout), read_timeout),
                    verify=True,
                )
        except requests.exceptions.RequestException as exc:
            return self._handle_send_exception(exc)
        return self._parse_delivery_response(resp, bytes_sent=fsize)

    def send_media_group(
        self,
        file_paths: list[Path | str],
        *,
        media_type: str = "document",
        chat_id: str | int | None = None,
        reply_to_message_id: int | None = None,
        protect_content: bool = False,
        timeout: int | None = None,
    ) -> TelegramDeliveryResult:
        """Send 2..10 PNG files as a single Telegram media group (no captions)."""
        import contextlib as _ctx
        import json as _json

        paths = [Path(p) for p in file_paths]
        if len(paths) < 2 or len(paths) > 10:
            return TelegramDeliveryResult(
                "failed",
                retryable=False,
                error=f"Telegram sendMediaGroup requires 2..10 files, got {len(paths)}.",
            )
        target_chat = str(chat_id or getattr(self, "chat_id", "") or "").strip()
        if not target_chat:
            return TelegramDeliveryResult(
                "failed", retryable=False, error="Missing Telegram chat_id."
            )
        kind = "photo" if str(media_type).lower() == "photo" else "document"
        media_spec: list[dict[str, str]] = []
        total_bytes = 0
        read_timeout = int(timeout or max(self.timeout_seconds, 180))
        with _ctx.ExitStack() as stack:
            files: dict[str, Any] = {}
            for idx, fp in enumerate(paths):
                if not fp.is_file():
                    return TelegramDeliveryResult(
                        "failed", retryable=False, error=f"Media file not found: {fp}"
                    )
                total_bytes += fp.stat().st_size
                attach_key = f"file{idx}"
                media_spec.append({"type": kind, "media": f"attach://{attach_key}"})
                fh = stack.enter_context(open(fp, "rb"))
                files[attach_key] = (fp.name, fh, "image/png")
            form: dict[str, Any] = {
                "chat_id": target_chat,
                "media": _json.dumps(media_spec, separators=(",", ":")),
            }
            if reply_to_message_id is not None:
                form["reply_to_message_id"] = str(int(reply_to_message_id))
                form["allow_sending_without_reply"] = "true"
            if protect_content:
                form["protect_content"] = "true"
            try:
                resp = self.session.post(
                    self._endpoint("sendMediaGroup"),
                    data=form,
                    files=files,
                    timeout=(min(15, read_timeout), read_timeout),
                    verify=True,
                )
            except requests.exceptions.RequestException as exc:
                return self._handle_send_exception(exc)
        return self._parse_delivery_response(resp, bytes_sent=total_bytes)
