"""Lazy Groq chat model construction.

Importing this module never requires credentials or constructs a client.
Agents request the model on first invocation so missing configuration produces
an actionable, secret-free error instead of an import failure.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable

from .config import ConfigurationError

logger = logging.getLogger(__name__)

_llm: Any = None
_llm_lock = threading.Lock()


def _groq_model_name() -> str:
    return (
        os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
        or "openai/gpt-oss-120b"
    )


def get_llm():
    """Create and cache the configured ChatGroq client."""

    global _llm

    if _llm is not None:
        return _llm

    with _llm_lock:
        if _llm is not None:
            return _llm

        api_key = os.getenv("GROQ_API_KEY", "").strip()
        if not api_key:
            raise ConfigurationError(
                "GROQ_API_KEY is not configured. Add it to .env or the "
                "environment before running the coding agents."
            )

        try:
            from langchain_groq import ChatGroq
        except ImportError as exc:  # pragma: no cover - dependency issue
            raise ConfigurationError(
                "langchain-groq is not installed. Install dependencies from "
                "requirements.txt."
            ) from exc

        _llm = ChatGroq(
            model=_groq_model_name(),
            temperature=0,
            api_key=api_key,
        )
        return _llm


def reset_llm_cache() -> None:
    """Clear the cached model (used by tests/configuration reloads)."""

    global _llm
    with _llm_lock:
        _llm = None


class LazyStructuredLLM:
    """Defer structured-output model creation until the first invocation."""

    def __init__(self, builder: Callable[[], Any]) -> None:
        self._builder = builder
        self._delegate: Any = None
        self._lock = threading.Lock()

    def _get(self):
        if self._delegate is None:
            with self._lock:
                if self._delegate is None:
                    self._delegate = self._builder()
        return self._delegate

    def invoke(self, *args, **kwargs):
        return self._get().invoke(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._get(), name)


class LazyBoundLLM:
    """Defer bind_tools model creation until the first invocation."""

    def __init__(self, builder: Callable[[], Any]) -> None:
        self._builder = builder
        self._delegate: Any = None
        self._lock = threading.Lock()

    def _get(self):
        if self._delegate is None:
            with self._lock:
                if self._delegate is None:
                    self._delegate = self._builder()
        return self._delegate

    def invoke(self, *args, **kwargs):
        return self._get().invoke(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._get(), name)


class _LazyChatLLM:
    """Backward-compatible lazy proxy for the base chat model."""

    def _get(self):
        return get_llm()

    def invoke(self, *args, **kwargs):
        return self._get().invoke(*args, **kwargs)

    def with_structured_output(self, schema, *args, **kwargs):
        return LazyStructuredLLM(
            lambda: get_llm().with_structured_output(
                schema, *args, **kwargs
            )
        )

    def bind_tools(self, tools, *args, **kwargs):
        return LazyBoundLLM(
            lambda: get_llm().bind_tools(tools, *args, **kwargs)
        )

    def __getattr__(self, name: str):
        return getattr(self._get(), name)


llm = _LazyChatLLM()
