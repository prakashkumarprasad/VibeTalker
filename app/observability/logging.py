"""Structured logging with correlation IDs and secret redaction."""

from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
import time
from contextlib import contextmanager
from typing import Iterator

from .redaction import redact_sensitive_text

_correlation_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "vibetalker_correlation_id", default=""
)
_session_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "vibetalker_session_id", default=""
)

_HANDLER_MARKER = "_vibetalker_handler"


def current_correlation_id() -> str:
    return _correlation_id.get()


def current_session_id() -> str:
    return _session_id.get()


@contextmanager
def log_context(
    *,
    correlation_id: str = "",
    session_id: str = "",
) -> Iterator[None]:
    correlation_token = _correlation_id.set(correlation_id)
    session_token = _session_id.set(session_id)
    try:
        yield
    finally:
        _correlation_id.reset(correlation_token)
        _session_id.reset(session_token)


class _RedactingFormatter(logging.Formatter):
    def __init__(self, *, json_output: bool = False) -> None:
        super().__init__()
        self.json_output = json_output

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        message = redact_sensitive_text(message)
        exc_text = ""
        if record.exc_info:
            exc_text = redact_sensitive_text(
                self.formatException(record.exc_info)
            )
        elif record.exc_text:
            exc_text = redact_sensitive_text(record.exc_text)

        correlation_id = current_correlation_id()
        session_id = current_session_id()

        if self.json_output:
            payload = {
                "timestamp": time.strftime(
                    "%Y-%m-%dT%H:%M:%S",
                    time.localtime(record.created),
                ),
                "level": record.levelname,
                "logger": record.name,
                "message": message,
                "session_id": session_id,
                "correlation_id": correlation_id,
            }
            if exc_text:
                payload["exception"] = exc_text
            return json.dumps(payload, ensure_ascii=False)

        parts = [
            time.strftime(
                "%Y-%m-%d %H:%M:%S",
                time.localtime(record.created),
            ),
            record.levelname,
        ]
        if session_id:
            parts.append(f"session={session_id[:8]}")
        if correlation_id:
            parts.append(f"corr={correlation_id[:8]}")
        parts.append(f"{record.name}: {message}")
        line = " ".join(parts)
        if exc_text:
            line += "\n" + exc_text
        return line


def _resolve_level(level: str | int | None) -> int:
    if isinstance(level, int):
        return level
    name = (
        level
        or os.getenv("VIBETALKER_LOG_LEVEL", "INFO")
    ).strip().upper()
    return getattr(logging, name, logging.INFO)


def configure_logging(
    level: str | int | None = None,
    *,
    json_output: bool | None = None,
) -> logging.Logger:
    """Configure application logging once; safe to call repeatedly."""

    if json_output is None:
        json_output = os.getenv(
            "VIBETALKER_LOG_JSON", "false"
        ).strip().lower() in {"1", "true", "yes", "on"}

    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    setattr(handler, _HANDLER_MARKER, True)
    handler.setFormatter(_RedactingFormatter(json_output=json_output))

    root.addHandler(handler)
    root.setLevel(_resolve_level(level))
    return root
