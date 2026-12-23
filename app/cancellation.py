"""Cooperative cancellation support shared by tools, UI, and execution."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator


class CancellationToken:
    """Thread-safe cancellation signal."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float) -> bool:
        return self._event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled():
            raise CancelledError("Operation was cancelled.")


class CancelledError(RuntimeError):
    """Raised when the active operation has been cancelled."""


_current_token: ContextVar[CancellationToken | None] = ContextVar(
    "vibetalker_cancellation_token", default=None
)


def current_token() -> CancellationToken | None:
    return _current_token.get()


@contextmanager
def cancellation_scope(token: CancellationToken) -> Iterator[CancellationToken]:
    reset = _current_token.set(token)
    try:
        yield token
    finally:
        _current_token.reset(reset)
