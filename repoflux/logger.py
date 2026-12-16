"""Structured, rotating, secret-redacting logging configuration."""

from __future__ import annotations

import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from repoflux.security import (
    GLOBAL_REDACTOR,
    RedactingLogFilter,
    SecretRedactor,
    ensure_private_dir,
)
from repoflux.utils import utc_now_iso


class RedactingFormatter(logging.Formatter):
    """Formatter that also redacts tracebacks and exception messages."""

    def __init__(
        self, fmt: str, datefmt: str | None = None, redactor: SecretRedactor | None = None
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._redactor = redactor or GLOBAL_REDACTOR

    def format(self, record: logging.LogRecord) -> str:
        return self._redactor.redact(super().format(record))


class JsonRedactingFormatter(logging.Formatter):
    """JSON-lines formatter for machine-readable logs with redaction."""

    def __init__(self, redactor: SecretRedactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor or GLOBAL_REDACTOR

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": utc_now_iso(),
            "level": record.levelname,
            "logger": record.name,
            "message": self._redactor.redact(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = self._redactor.redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(
    log_dir: Path | None = None,
    *,
    level: str = "INFO",
    rotation: bool = True,
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 5,
    json_format: bool = False,
    quiet: bool = False,
    log_filename: str = "repoflux.log",
    redactor: SecretRedactor | None = None,
) -> logging.Logger:
    """Configure the ``repoflux`` logger hierarchy idempotently."""
    active_redactor = redactor or GLOBAL_REDACTOR
    logger = logging.getLogger("repoflux")
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    # Close and replace existing handlers to stay idempotent across reloads/tests.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            continue
    for flt in list(logger.filters):
        logger.removeFilter(flt)

    redact_filter = RedactingLogFilter(active_redactor)
    logger.addFilter(redact_filter)

    file_formatter: logging.Formatter
    if json_format:
        file_formatter = JsonRedactingFormatter(active_redactor)
    else:
        file_formatter = RedactingFormatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
            redactor=active_redactor,
        )

    if log_dir is not None:
        ensure_private_dir(log_dir, mode=0o700)
        log_path = Path(log_dir) / log_filename
        file_handler: logging.Handler
        if rotation:
            file_handler = RotatingFileHandler(
                log_path,
                maxBytes=max(10240, int(max_bytes)),
                backupCount=max(1, int(backup_count)),
                encoding="utf-8",
            )
        else:
            file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(file_formatter)
        file_handler.addFilter(redact_filter)
        logger.addHandler(file_handler)

    if not quiet:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setLevel(numeric_level)
        console_handler.setFormatter(
            RedactingFormatter(
                fmt="%(levelname)-8s | %(message)s",
                redactor=active_redactor,
            )
        )
        console_handler.addFilter(redact_filter)
        logger.addHandler(console_handler)

    return logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the ``repoflux`` namespace."""
    if name.startswith("repoflux"):
        return logging.getLogger(name)
    return logging.getLogger(f"repoflux.{name}")
