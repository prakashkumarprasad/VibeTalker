import logging
import os
import re

from typing import Optional

from langfuse import Langfuse, propagate_attributes
from langfuse.langchain import CallbackHandler

from langfuse.types import (
    MaskOtelSpansParams,
    MaskOtelSpansResult,
    OtelSpanPatch,
)


logger = logging.getLogger(__name__)

_client = None
_handler = None


# Detect common secret assignments and redact their values.
SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b("
    r"[\w.-]*(?:api[_-]?key|secret[_-]?key|"
    r"access[_-]?token|auth[_-]?token|"
    r"password|passwd|client[_-]?secret)"
    r")(\s*[:=]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)

SECRET_TOKEN_PATTERN = re.compile(
    r"\b(?:"
    r"gsk_[A-Za-z0-9_-]{16,}|"
    r"sk-lf-[A-Za-z0-9_-]{16,}|"
    r"pk-lf-[A-Za-z0-9_-]{16,}|"
    r"ghp_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}"
    r")\b"
)

BEARER_PATTERN = re.compile(
    r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"
)

MONGODB_URI_PATTERN = re.compile(
    r"(mongodb(?:\+srv)?://[^:\s/@]+:)[^@\s]+(@)"
)


def redact_sensitive_text(value: str) -> str:
    """Redact common secrets before telemetry is exported."""

    value = SECRET_ASSIGNMENT_PATTERN.sub(
        r"\1\2[REDACTED]",
        value,
    )

    value = SECRET_TOKEN_PATTERN.sub(
        "[REDACTED TOKEN]",
        value,
    )

    value = BEARER_PATTERN.sub(
        "Bearer [REDACTED]",
        value,
    )

    value = MONGODB_URI_PATTERN.sub(
        r"\1[REDACTED]\2",
        value,
    )

    return value

def mask_otel_spans(
    *,
    params: MaskOtelSpansParams,
) -> Optional[MaskOtelSpansResult]:
    """
    Redact sensitive information from exported OpenTelemetry
    span attributes before they reach Langfuse.
    """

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
    ).lower() in {"true", "1", "yes"}

    if not enabled:
        logger.info("Langfuse tracing is disabled.")
        return None, None

    required_keys = [
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    ]

    if not all(os.getenv(key) for key in required_keys):
        logger.warning(
            "Langfuse credentials are missing. "
            "Tracing is disabled."
        )
        return None, None

    if _client is not None and _handler is not None:
        return _client, _handler

    try:
        _client = Langfuse(
            mask_otel_spans=mask_otel_spans
        )

        _handler = CallbackHandler()

        logger.info("Langfuse initialized successfully.")

        return _client, _handler

    except Exception:
        logger.exception(
            "Langfuse initialization failed. "
            "Continuing without tracing."
        )

        _client = None
        _handler = None

        return None, None


def invoke_graph_with_tracing(
    graph,
    payload,
    config,
    client,
    handler,
    run_name: str,
):
    """
    Run LangGraph with Langfuse tracing.

    Keeps the existing LangGraph configuration,
    including its MongoDB thread_id.
    """

    if handler is None:
        return graph.invoke(
            payload,
            config=config,
        )

    traced_config = dict(config)

    callbacks = traced_config.get("callbacks", [])

    if callbacks is None:
        callbacks = []
    elif not isinstance(callbacks, (list, tuple)):
        callbacks = [callbacks]

    traced_config["callbacks"] = [
        *callbacks,
        handler,
    ]

    traced_config["run_name"] = run_name

    thread_id = (
        config.get("configurable", {})
        .get("thread_id", "default-session")
    )

    try:
        with propagate_attributes(
            trace_name="VibeTalker",
            session_id=str(thread_id),
            tags=[
                "vibetalker",
                "langgraph",
                "groq",
            ],
            metadata={
                "application": "VibeTalker",
                "environment": os.getenv(
                    "LANGFUSE_TRACING_ENVIRONMENT",
                    "development",
                ),
            },
        ):

            return graph.invoke(
                payload,
                config=traced_config,
            )

    finally:
        if client is not None:
            try:
                client.flush()
            except Exception:
                logger.exception(
                    "Failed to flush Langfuse traces."
                )


def flush_langfuse(client):
    """Flush pending observations before application exit."""

    if client is not None:
        try:
            client.flush()
        except Exception:
            logger.exception(
                "Langfuse flush failed."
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

    if handler is not None:
        callbacks = [*callbacks, handler]

    traced_config["callbacks"] = callbacks
    traced_config["run_name"] = run_name

    try:

        if handler is None:

            yield from graph.stream(
                payload,
                config=traced_config,
                stream_mode=[
                    "tasks",
                    "updates",
                    "values",
                ],
                version="v2",
            )

        else:

            thread_id = (
                config.get("configurable", {})
                .get("thread_id", "default-session")
            )

            with propagate_attributes(
                trace_name="VibeTalker",
                session_id=str(thread_id),
                tags=[
                    "vibetalker",
                    "langgraph",
                    "groq",
                ],
                metadata={
                    "application": "VibeTalker",
                    "environment": os.getenv(
                        "LANGFUSE_TRACING_ENVIRONMENT",
                        "development",
                    ),
                },
            ):

                yield from graph.stream(
                    payload,
                    config=traced_config,
                    stream_mode=[
                        "tasks",
                        "updates",
                        "values",
                    ],
                    version="v2",
                )

    finally:

        if client is not None:
            try:
                client.flush()
            except Exception:
                logger.exception(
                    "Langfuse flush failed during streaming."
                )
