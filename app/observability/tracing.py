"""Optional Langfuse observability integration.

Langfuse is imported lazily so a missing or misconfigured tracing dependency
never prevents VibeTalker from starting or streaming graph updates.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any, Optional

from .redaction import redact_sensitive_text

if TYPE_CHECKING:  # pragma: no cover
    from langfuse.types import MaskOtelSpansParams, MaskOtelSpansResult

logger = logging.getLogger(__name__)

_client = None
_handler = None


def mask_otel_spans(
    *,
    params: "MaskOtelSpansParams",
) -> Optional["MaskOtelSpansResult"]:
    """
    Redact sensitive information from exported OpenTelemetry
    span attributes before they reach Langfuse.
    """

    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

    patches = {}

    for identifier, span in params.spans.items():

        replacements = {}

        for key, value in span.attributes.items():

            if isinstance(value, str):

                masked_value = redact_sensitive_text(value)

                if masked_value != value:
                    replacements[key] = masked_value

        if replacements:
            patches[identifier] = OtelSpanPatch(
                set_attributes=replacements
            )

    return MaskOtelSpansResult(
        span_patches=patches
    )


def initialize_langfuse():
    """
    Initialize Langfuse once.
    Returns (client, callback_handler).

    If tracing is disabled or unavailable, VibeTalker
    continues working without observability.
    """

    global _client, _handler

    enabled = os.getenv(
        "LANGFUSE_TRACING_ENABLED", "true"
    ).strip().lower() in {"true", "1", "yes", "on"}

    if not enabled:
        logger.info("Langfuse tracing is disabled.")
        return None, None

    required_keys = [
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    ]

    if not all(os.getenv(key) for key in required_keys):
        logger.warning(
            "Langfuse credentials are missing. Tracing is disabled."
        )
        return None, None

    if _client is not None and _handler is not None:
        return _client, _handler

    try:
        from langfuse import Langfuse
        from langfuse.langchain import CallbackHandler

        _client = Langfuse(
            mask_otel_spans=mask_otel_spans
        )
        _handler = CallbackHandler()

        logger.info("Langfuse initialized successfully.")
        return _client, _handler

    except Exception:
        logger.warning(
            "Langfuse initialization failed. Continuing without tracing.",
            exc_info=True,
        )
        _client = None
        _handler = None
        return None, None


def flush_langfuse(client):
    """Flush pending observations before application exit."""

    if client is not None:
        try:
            client.flush()
        except Exception:
            logger.warning("Langfuse flush failed.", exc_info=True)


def shutdown_langfuse(client) -> None:
    """Flush and shut down the Langfuse client if supported."""

    if client is None:
        return
    flush_langfuse(client)
    shutdown = getattr(client, "shutdown", None)
    if callable(shutdown):
        try:
            shutdown()
        except Exception:
            logger.warning("Langfuse shutdown failed.", exc_info=True)


def _stream_graph(graph, payload, config, stream_mode, version):
    yield from graph.stream(
        payload,
        config=config,
        stream_mode=stream_mode,
        version=version,
    )


def stream_graph_with_tracing(
    graph,
    payload,
    config,
    client=None,
    handler=None,
    run_name="vibetalker-task",
):
    """
    Stream LangGraph execution events while retaining
    Langfuse callbacks and session metadata.
    """

    traced_config = dict(config or {})

    callbacks = traced_config.get("callbacks", [])

    if callbacks is None:
        callbacks = []
    elif not isinstance(callbacks, (list, tuple)):
        callbacks = [callbacks]
    else:
        callbacks = list(callbacks)

    if handler is not None:
        callbacks = [*callbacks, handler]

    traced_config["callbacks"] = callbacks
    traced_config["run_name"] = run_name

    stream_mode = [
        "tasks",
        "updates",
        "values",
    ]

    if handler is None:
        yield from _stream_graph(
            graph,
            payload,
            traced_config,
            stream_mode,
            "v2",
        )
        return

    thread_id = (
        traced_config.get("configurable", {}) or {}
    ).get("thread_id")

    attributes: dict[str, Any] = {
        "trace_name": "VibeTalker",
        "tags": [
            "vibetalker",
            "langgraph",
            "groq",
        ],
        "metadata": {
            "application": "VibeTalker",
            "environment": os.getenv(
                "LANGFUSE_TRACING_ENVIRONMENT",
                "development",
            ),
        },
    }
    if thread_id:
        attributes["session_id"] = str(thread_id)

    trace_context = None
    try:
        from langfuse import propagate_attributes

        trace_context = propagate_attributes(**attributes)
    except Exception:
        logger.warning(
            "Langfuse tracing context unavailable; continuing untraced.",
            exc_info=True,
        )

    entered = False
    if trace_context is not None:
        try:
            trace_context.__enter__()
            entered = True
        except Exception:
            logger.warning(
                "Langfuse tracing context failed to start; continuing untraced.",
                exc_info=True,
            )
            trace_context = None

    try:
        yield from _stream_graph(
            graph,
            payload,
            traced_config,
            stream_mode,
            "v2",
        )
    finally:
        if entered and trace_context is not None:
            try:
                trace_context.__exit__(None, None, None)
            except Exception:
                logger.warning(
                    "Langfuse tracing context failed to close.",
                    exc_info=True,
                )
        if client is not None:
            try:
                client.flush()
            except Exception:
                logger.warning(
                    "Langfuse flush failed during streaming.",
                    exc_info=True,
                )
