"""Secure administrator authentication, opaque DB-backed sessions, CSRF & lockout."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from repoflux.database import Database
from repoflux.security import SecurityError, hash_password, verify_password
from repoflux.utils import parse_iso, to_iso, utc_now

SESSION_COOKIE_NAME = "rf_session"
CSRF_HEADER_NAME = "x-csrf-token"

_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,32}$")
_LOCKOUT_THRESHOLD = 5
_IP_WINDOW_MINUTES = 15
_IP_MAX_FAILURES = 20

# Dummy hash verified on unknown usernames to equalize login timing.
_DUMMY_HASH = hash_password("RepoFlux-Dummy-Timing-Equalizer-Not-Valid-9x!")


class AuthError(RuntimeError):
    """Raised on authentication/authorization failures with an HTTP status code."""

    def __init__(
        self, message: str, *, status_code: int = 401, retry_after: int | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True)
class AuthenticatedSession:
    token_hash: str
    user_id: int
    username: str
    role: str
    csrf_token: str
    expires_at: str


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def validate_username(username: str) -> str:
    cleaned = str(username or "").strip()
    if not _USERNAME_RE.match(cleaned):
        raise AuthError(
            "Username must be 3–32 characters (letters, digits, '.', '_' or '-').",
            status_code=400,
        )
    return cleaned


class AuthService:
    """Manages first-time admin setup, login, lockout, sessions, and CSRF tokens."""

    def __init__(self, db: Database, *, session_timeout_minutes: int = 60) -> None:
        self.db = db
        self.session_timeout_minutes = max(5, int(session_timeout_minutes))

    def needs_setup(self) -> bool:
        return not self.db.has_any_web_user()

    def setup_admin(
        self,
        username: str,
        password: str,
        *,
        ip_address: str = "",
        user_agent: str = "",
        allow_reset: bool = False,
    ) -> tuple[AuthenticatedSession, str]:
        """Create the initial admin account (or reset when explicitly requested via CLI)."""
        if not allow_reset and not self.needs_setup():
            raise AuthError("An administrator account is already configured.", status_code=409)
        clean_user = validate_username(username)
        try:
            pw_hash = hash_password(password)
        except SecurityError as exc:
            raise AuthError(str(exc), status_code=400) from exc
        user = self.db.create_or_update_web_admin(clean_user, pw_hash)
        # Rotate / revoke any prior sessions when resetting credentials.
        self.db.revoke_all_web_sessions(int(user["id"]))
        self.db.record_web_audit(
            action="auth.setup_admin" if not allow_reset else "auth.password_reset",
            username=clean_user,
            ip_address=ip_address,
            outcome="ok",
        )
        return self._issue_session(user, ip_address=ip_address, user_agent=user_agent)

    def change_password(
        self,
        user_id: int,
        current_password: str,
        new_password: str,
        *,
        ip_address: str = "",
        user_agent: str = "",
    ) -> tuple[AuthenticatedSession, str]:
        user = self.db.get_web_user_by_id(user_id)
        if not user or not verify_password(current_password, str(user["password_hash"])):
            raise AuthError("Current password is incorrect.", status_code=401)
        try:
            new_hash = hash_password(new_password)
        except SecurityError as exc:
            raise AuthError(str(exc), status_code=400) from exc
        updated = self.db.create_or_update_web_admin(str(user["username"]), new_hash)
        self.db.revoke_all_web_sessions(int(user["id"]))
        self.db.record_web_audit(
            action="auth.password_changed",
            username=str(user["username"]),
            ip_address=ip_address,
            outcome="ok",
        )
        return self._issue_session(updated, ip_address=ip_address, user_agent=user_agent)

    def login(
        self,
        username: str,
        password: str,
        *,
        ip_address: str = "",
        user_agent: str = "",
        previous_token: str | None = None,
    ) -> tuple[AuthenticatedSession, str]:
        """Verify credentials, enforce lockout & rate limit, and issue a fresh session token."""
        if self.needs_setup():
            raise AuthError("Initial administrator setup is required.", status_code=409)
        now = utc_now()
        window_start = to_iso(now - timedelta(minutes=_IP_WINDOW_MINUTES)) or ""
        recent_ip_fails = self.db.count_recent_failed_logins(ip_address or "unknown", window_start)
        if recent_ip_fails >= _IP_MAX_FAILURES:
            self.db.record_web_audit(
                action="auth.login_blocked_rate_limit",
                username=username,
                ip_address=ip_address,
                outcome="denied",
            )
            raise AuthError(
                "Too many failed login attempts from this address. Try again later.",
                status_code=429,
                retry_after=_IP_WINDOW_MINUTES * 60,
            )

        clean_user = str(username or "").strip()
        user = self.db.get_web_user(clean_user)
        if user is None:
            verify_password(str(password or ""), _DUMMY_HASH)
            self.db.record_web_login_result(
                ip_address=ip_address or "unknown",
                username=clean_user,
                succeeded=False,
            )
            self.db.record_web_audit(
                action="auth.login_failed",
                username=clean_user,
                ip_address=ip_address,
                outcome="denied",
                detail="unknown_user",
            )
            raise AuthError("Invalid username or password.", status_code=401)

        locked_dt = parse_iso(user.get("locked_until"))
        if locked_dt is not None and locked_dt > now:
            remaining = max(1, int((locked_dt - now).total_seconds()))
            raise AuthError(
                f"Account temporarily locked after repeated failures. Retry in {remaining}s.",
                status_code=429,
                retry_after=remaining,
            )

        if not verify_password(str(password or ""), str(user["password_hash"])):
            fails = int(user.get("failed_attempts", 0)) + 1
            locked_until: str | None = None
            if fails >= _LOCKOUT_THRESHOLD:
                # Progressive lockout: 30s, 60s, 120s, ... capped at 1800s.
                exponent = min(6, fails - _LOCKOUT_THRESHOLD)
                lock_seconds = min(1800, 30 * (2**exponent))
                locked_until = to_iso(now + timedelta(seconds=lock_seconds))
            self.db.record_web_login_result(
                ip_address=ip_address or "unknown",
                username=clean_user,
                succeeded=False,
                user_id=int(user["id"]),
                failed_attempts=fails,
                locked_until=locked_until,
            )
            self.db.record_web_audit(
                action="auth.login_failed",
                username=clean_user,
                ip_address=ip_address,
                outcome="denied",
                detail=f"attempt={fails}",
            )
            if locked_until:
                raise AuthError(
                    "Invalid username or password. Account temporarily locked.",
                    status_code=429,
                )
            raise AuthError("Invalid username or password.", status_code=401)

        # Rotate away any previous session to prevent session fixation.
        if previous_token:
            self.db.revoke_web_session(hash_session_token(previous_token))

        self.db.record_web_login_result(
            ip_address=ip_address or "unknown",
            username=clean_user,
            succeeded=True,
            user_id=int(user["id"]),
        )
        self.db.record_web_audit(
            action="auth.login",
            username=str(user["username"]),
            ip_address=ip_address,
            outcome="ok",
        )
        self.db.prune_expired_web_sessions()
        return self._issue_session(user, ip_address=ip_address, user_agent=user_agent)

    def _issue_session(
        self, user: dict[str, Any], *, ip_address: str = "", user_agent: str = ""
    ) -> tuple[AuthenticatedSession, str]:
        raw_token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        token_hash = hash_session_token(raw_token)
        expires_at = to_iso(utc_now() + timedelta(minutes=self.session_timeout_minutes)) or ""
        self.db.create_web_session(
            token_hash=token_hash,
            user_id=int(user["id"]),
            csrf_token=csrf_token,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        return (
            AuthenticatedSession(
                token_hash=token_hash,
                user_id=int(user["id"]),
                username=str(user["username"]),
                role=str(user.get("role", "admin")),
                csrf_token=csrf_token,
                expires_at=expires_at,
            ),
            raw_token,
        )

    def validate_session(self, raw_token: str | None) -> AuthenticatedSession | None:
        if not raw_token or len(raw_token) < 16:
            return None
        token_hash = hash_session_token(raw_token)
        row = self.db.get_web_session_by_hash(token_hash)
        if row is None:
            return None
        expires_dt = parse_iso(row.get("expires_at"))
        now = utc_now()
        if expires_dt is None or expires_dt <= now:
            self.db.revoke_web_session(token_hash)
            return None
        # Extend sliding expiration only when >5 minutes have elapsed to avoid write spam.
        last_dt = parse_iso(row.get("last_seen_at"))
        expires_at = str(row["expires_at"])
        if last_dt is None or (now - last_dt).total_seconds() >= 300:
            new_exp = to_iso(now + timedelta(minutes=self.session_timeout_minutes))
            self.db.touch_web_session(token_hash, new_expires_at=new_exp)
            if new_exp:
                expires_at = new_exp
        return AuthenticatedSession(
            token_hash=token_hash,
            user_id=int(row["user_id"]),
            username=str(row["username"]),
            role=str(row.get("role", "admin")),
            csrf_token=str(row["csrf_token"]),
            expires_at=expires_at,
        )

    def verify_csrf(self, session: AuthenticatedSession, header_value: str | None) -> bool:
        if not header_value:
            return False
        return hmac.compare_digest(session.csrf_token, str(header_value).strip())

    def logout(
        self, raw_token: str | None, *, username: str | None = None, ip_address: str = ""
    ) -> None:
        if raw_token:
            self.db.revoke_web_session(hash_session_token(raw_token))
        if username:
            self.db.record_web_audit(
                action="auth.logout",
                username=username,
                ip_address=ip_address,
                outcome="ok",
            )
