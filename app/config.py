"""Central configuration and validation for VibeTalker.

Environment variables are loaded once from the project-local ``.env`` file.
Secrets are never logged or included in error messages.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Project root
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Load only the project-local .env (never log or commit it).
load_dotenv(PROJECT_ROOT / ".env")

# Workspace that the coding agent is allowed to access
WORKSPACE_ROOT = Path(
    os.getenv("VIBETALKER_WORKSPACE", "").strip() or str(PROJECT_ROOT)
).expanduser().resolve()

# Files and directories to ignore when scanning or copying a workspace.
IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".idea",
    ".vscode",
    ".pytest_cache",
    "dist",
    "build",
    ".mypy_cache",
    ".ruff_cache",
}

SENSITIVE_FILES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "secrets.json",
    "id_rsa",
    "id_ed25519",
}

# Allow the documented template to be read/edited while blocking real env files.
SENSITIVE_EXCEPTIONS = {".env.example"}

MAX_FILE_SIZE = 1_000_000

# LLM configuration
GROQ_MODEL = os.getenv("GROQ_MODEL", "").strip() or "openai/gpt-oss-120b"

# Database (no insecure fallback credentials)
MONGODB_URI = os.getenv("MONGODB_URI", "")
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "checkpointing_db")
MONGODB_CHECKPOINT_COLLECTION = os.getenv(
    "MONGODB_CHECKPOINT_COLLECTION", "checkpoints"
)
MONGODB_WRITES_COLLECTION = os.getenv(
    "MONGODB_WRITES_COLLECTION", "checkpoint_writes"
)
MONGODB_SESSION_COLLECTION = os.getenv(
    "MONGODB_SESSION_COLLECTION", "vibetalker_sessions"
)
DEFAULT_CHECKPOINT_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days

# Execution isolation
EXECUTION_BACKEND = os.getenv("VIBETALKER_EXECUTION_BACKEND", "docker").strip().lower()
EXECUTOR_IMAGE = os.getenv(
    "VIBETALKER_EXECUTOR_IMAGE", "vibetalker-executor:latest"
)

# Voice / TTS
PIPER_MODEL_DIR = Path(
    os.getenv("VIBETALKER_PIPER_MODEL_DIR", "").strip()
    or str(PROJECT_ROOT / "models" / "piper")
).expanduser()
TTS_ENABLED = os.getenv("VIBETALKER_TTS_ENABLED", "true").strip().lower() not in {
    "0",
    "false",
    "no",
}
PLAYBACK_BACKEND = os.getenv("VIBETALKER_PLAYBACK_BACKEND", "auto").strip().lower()
SPEECH_RECOGNITION_LANGUAGE = os.getenv(
    "VIBETALKER_SPEECH_LANGUAGE", "en-IN"
)

# Observability
LOG_LEVEL = os.getenv("VIBETALKER_LOG_LEVEL", "INFO").upper()
LOG_JSON = os.getenv("VIBETALKER_LOG_JSON", "false").strip().lower() in {
    "1",
    "true",
    "yes",
}


class ConfigurationError(RuntimeError):
    """Raised when required runtime configuration is missing or invalid."""


def _read_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _read_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer.") from exc
    if minimum is not None and value < minimum:
        raise ConfigurationError(f"{name} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise ConfigurationError(f"{name} must be at most {maximum}.")
    return value


def _read_float(
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number.") from exc
    if minimum is not None and value < minimum:
        raise ConfigurationError(f"{name} must be at least {minimum}.")
    if maximum is not None and value > maximum:
        raise ConfigurationError(f"{name} must be at most {maximum}.")
    return value


def ttl_seconds_from_env() -> int | None:
    """Return configured checkpoint TTL or None when TTL is disabled.

    A value of 0 disables TTL expiry. Invalid values raise ConfigurationError.
    """

    raw = os.getenv("MONGODB_CHECKPOINT_TTL_SECONDS")
    if raw is None:
        return DEFAULT_CHECKPOINT_TTL_SECONDS
    raw = raw.strip()
    if not raw:
        return DEFAULT_CHECKPOINT_TTL_SECONDS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(
            "MONGODB_CHECKPOINT_TTL_SECONDS must be an integer."
        ) from exc
    if value < 0:
        raise ConfigurationError(
            "MONGODB_CHECKPOINT_TTL_SECONDS must be zero or positive."
        )
    return None if value == 0 else value


@dataclass(frozen=True)
class ExecutionSettings:
    backend: str
    image: str
    cpus: float
    memory_mb: int
    pids_limit: int
    max_output_bytes: int
    compile_timeout_seconds: int
    snapshot_max_bytes: int
    snapshot_max_files: int
    network: str


@dataclass(frozen=True)
class RuntimeSettings:
    workspace_root: Path
    mongodb_uri: str
    mongodb_db_name: str
    mongodb_checkpoint_collection: str
    mongodb_writes_collection: str
    mongodb_session_collection: str
    groq_model: str
    execution: ExecutionSettings
    checkpoint_ttl_seconds: int | None
    user_id: str


def _default_user_id() -> str:
    configured = os.getenv("VIBETALKER_USER_ID", "").strip()
    if configured:
        return configured
    for key in ("USERNAME", "USER", "LOGNAME"):
        value = os.getenv(key, "").strip()
        if value:
            return value
    return "local"


def load_execution_settings() -> ExecutionSettings:
    backend = os.getenv(
        "VIBETALKER_EXECUTION_BACKEND", EXECUTION_BACKEND
    ).strip().lower()
    # Only genuinely isolated backends may be configured. There is no silent
    # host-execution fallback.
    if backend not in {"docker"}:
        raise ConfigurationError(
            "VIBETALKER_EXECUTION_BACKEND must be 'docker'. "
            "Direct host execution is not permitted."
        )
    return ExecutionSettings(
        backend=backend,
        image=os.getenv("VIBETALKER_EXECUTOR_IMAGE", EXECUTOR_IMAGE).strip(),
        cpus=_read_float("VIBETALKER_EXECUTOR_CPUS", 1.0, minimum=0.1, maximum=8.0),
        memory_mb=_read_int(
            "VIBETALKER_EXECUTOR_MEMORY_MB", 256, minimum=64, maximum=4096
        ),
        pids_limit=_read_int(
            "VIBETALKER_EXECUTOR_PIDS_LIMIT", 128, minimum=16, maximum=2048
        ),
        max_output_bytes=_read_int(
            "VIBETALKER_EXECUTOR_MAX_OUTPUT_BYTES",
            128 * 1024,
            minimum=1024,
            maximum=4 * 1024 * 1024,
        ),
        compile_timeout_seconds=_read_int(
            "VIBETALKER_COMPILE_TIMEOUT_SECONDS",
            60,
            minimum=5,
            maximum=300,
        ),
        snapshot_max_bytes=_read_int(
            "VIBETALKER_SNAPSHOT_MAX_BYTES",
            50 * 1024 * 1024,
            minimum=1024 * 1024,
            maximum=512 * 1024 * 1024,
        ),
        snapshot_max_files=_read_int(
            "VIBETALKER_SNAPSHOT_MAX_FILES",
            5000,
            minimum=1,
            maximum=100_000,
        ),
        network="none",
    )


def load_runtime_settings(*, require_secrets: bool = False) -> RuntimeSettings:
    """Load and validate runtime settings.

    Raises ConfigurationError with an actionable, secret-free message.
    """

    workspace = Path(
        os.getenv("VIBETALKER_WORKSPACE", "").strip() or str(PROJECT_ROOT)
    ).expanduser().resolve()

    if not workspace.exists() or not workspace.is_dir():
        raise ConfigurationError(
            "VIBETALKER_WORKSPACE must point to an existing directory."
        )
    if workspace == workspace.parent:
        raise ConfigurationError(
            "VIBETALKER_WORKSPACE cannot be a filesystem root."
        )

    mongo_uri = os.getenv("MONGODB_URI", "").strip()
    if require_secrets and not mongo_uri:
        raise ConfigurationError(
            "MONGODB_URI is not configured. Copy .env.example to .env and "
            "set a MongoDB connection URI with credentials."
        )

    if require_secrets and not os.getenv("GROQ_API_KEY", "").strip():
        raise ConfigurationError(
            "GROQ_API_KEY is not configured. Add it to .env or the environment."
        )

    execution = load_execution_settings()
    if not execution.image:
        raise ConfigurationError("VIBETALKER_EXECUTOR_IMAGE cannot be empty.")

    def _collection(env_name: str, default: str) -> str:
        value = os.getenv(env_name, default).strip()
        return value or default

    return RuntimeSettings(
        workspace_root=workspace,
        mongodb_uri=mongo_uri,
        mongodb_db_name=os.getenv(
            "MONGODB_DB_NAME", MONGODB_DB_NAME
        ).strip() or "checkpointing_db",
        mongodb_checkpoint_collection=_collection(
            "MONGODB_CHECKPOINT_COLLECTION", MONGODB_CHECKPOINT_COLLECTION
        ),
        mongodb_writes_collection=_collection(
            "MONGODB_WRITES_COLLECTION", MONGODB_WRITES_COLLECTION
        ),
        mongodb_session_collection=_collection(
            "MONGODB_SESSION_COLLECTION", MONGODB_SESSION_COLLECTION
        ),
        groq_model=(os.getenv("GROQ_MODEL", "").strip() or GROQ_MODEL),
        execution=execution,
        checkpoint_ttl_seconds=ttl_seconds_from_env(),
        user_id=_default_user_id(),
    )


def validate_runtime_config(*, require_secrets: bool = False) -> list[str]:
    """Return human-readable configuration problems without exposing secrets."""

    problems: list[str] = []
    try:
        load_runtime_settings(require_secrets=require_secrets)
    except ConfigurationError as exc:
        problems.append(str(exc))

    optional_checks = (
        lambda: _read_int(
            "VIBETALKER_MONGODB_TIMEOUT_MS", 3000, minimum=100, maximum=60000
        ),
        lambda: _read_int("VIBETALKER_MONGODB_RETRIES", 3, minimum=1, maximum=20),
        ttl_seconds_from_env,
    )
    for check in optional_checks:
        try:
            check()
        except ConfigurationError as exc:
            problems.append(str(exc))

    return problems
