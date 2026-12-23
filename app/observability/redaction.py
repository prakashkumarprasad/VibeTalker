"""Central secret redaction used by logs, errors, and telemetry."""

from __future__ import annotations

import os
import re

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
    r"github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{20,}"
    r")\b"
)

BEARER_PATTERN = re.compile(
    r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"
)

MONGODB_URI_PATTERN = re.compile(
    r"(mongodb(?:\+srv)?://[^:\s/@]+:)[^@\s]+(@)"
)

_ENV_SECRET_HINTS = ("API_KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD")


def _environment_secret_values() -> list[str]:
    values: list[str] = []
    for key, value in os.environ.items():
        if not value or len(value) < 8:
            continue
        upper = key.upper()
        if any(hint in upper for hint in _ENV_SECRET_HINTS):
            values.append(value)
    # Replace longer values first to avoid partial leftovers.
    return sorted(set(values), key=len, reverse=True)


def redact_sensitive_text(value: str) -> str:
    """Redact common secrets before they are logged or displayed."""

    if not isinstance(value, str):
        value = str(value)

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

    for secret in _environment_secret_values():
        if secret in value:
            value = value.replace(secret, "[REDACTED]")

    return value
