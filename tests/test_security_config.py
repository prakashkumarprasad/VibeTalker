import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from app import config
from app.observability.logging import (
    _RedactingFormatter,
    current_correlation_id,
    current_session_id,
    log_context,
)
from app.observability.redaction import redact_sensitive_text


def _clear_runtime_env(monkeypatch, tmp_path):
    for name in (
        "MONGODB_URI",
        "GROQ_API_KEY",
        "GROQ_MODEL",
        "VIBETALKER_WORKSPACE",
        "VIBETALKER_EXECUTION_BACKEND",
        "VIBETALKER_EXECUTOR_IMAGE",
        "VIBETALKER_PIPER_MODEL_DIR",
        "VIBETALKER_EXECUTOR_CPUS",
        "VIBETALKER_EXECUTOR_MEMORY_MB",
        "MONGODB_CHECKPOINT_TTL_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("VIBETALKER_WORKSPACE", str(tmp_path))


def test_config_requires_mongodb_and_groq_without_leaking_values(
    monkeypatch, tmp_path
):
    _clear_runtime_env(monkeypatch, tmp_path)
    secret = "super-secret-groq-value-12345"
    monkeypatch.setenv("GROQ_API_KEY", secret)

    with pytest.raises(config.ConfigurationError) as exc_info:
        config.load_runtime_settings(require_secrets=True)

    message = str(exc_info.value)
    assert "MONGODB_URI" in message
    assert secret not in message

    monkeypatch.setenv("MONGODB_URI", "mongodb://user:pass@localhost:27017/db")
    monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(config.ConfigurationError) as exc_info:
        config.load_runtime_settings(require_secrets=True)
    assert "GROQ_API_KEY" in str(exc_info.value)


def test_config_accepts_valid_settings_and_empty_workspace_falls_back(
    monkeypatch, tmp_path
):
    _clear_runtime_env(monkeypatch, tmp_path)
    monkeypatch.setenv("VIBETALKER_WORKSPACE", "")
    monkeypatch.setenv("MONGODB_URI", "mongodb://localhost:27017/test")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("GROQ_MODEL", "")
    monkeypatch.setenv("VIBETALKER_EXECUTOR_IMAGE", "custom-executor:1")
    monkeypatch.setenv("VIBETALKER_EXECUTOR_CPUS", "0.5")
    monkeypatch.setenv("VIBETALKER_EXECUTOR_MEMORY_MB", "512")

    settings = config.load_runtime_settings(require_secrets=True)

    assert settings.workspace_root == config.PROJECT_ROOT
    assert settings.groq_model == "openai/gpt-oss-120b"
    assert settings.execution.backend == "docker"
    assert settings.execution.image == "custom-executor:1"
    assert settings.execution.cpus == 0.5
    assert settings.execution.memory_mb == 512
    assert settings.checkpoint_ttl_seconds == config.DEFAULT_CHECKPOINT_TTL_SECONDS


def test_config_rejects_host_execution_and_invalid_limits(monkeypatch, tmp_path):
    _clear_runtime_env(monkeypatch, tmp_path)
    monkeypatch.setenv("VIBETALKER_EXECUTION_BACKEND", "host")

    with pytest.raises(config.ConfigurationError) as exc_info:
        config.load_execution_settings()
    assert "host execution" in str(exc_info.value).lower()

    monkeypatch.setenv("VIBETALKER_EXECUTION_BACKEND", "docker")
    monkeypatch.setenv("VIBETALKER_EXECUTOR_MEMORY_MB", "1")
    with pytest.raises(config.ConfigurationError):
        config.load_execution_settings()

    monkeypatch.delenv("VIBETALKER_EXECUTOR_MEMORY_MB")
    monkeypatch.setenv("MONGODB_CHECKPOINT_TTL_SECONDS", "-1")
    with pytest.raises(config.ConfigurationError):
        config.ttl_seconds_from_env()

    monkeypatch.setenv("MONGODB_CHECKPOINT_TTL_SECONDS", "0")
    assert config.ttl_seconds_from_env() is None

    monkeypatch.setenv("MONGODB_CHECKPOINT_TTL_SECONDS", "120")
    assert config.ttl_seconds_from_env() == 120


def test_config_validation_reports_problems_without_secrets(monkeypatch, tmp_path):
    _clear_runtime_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MONGODB_URI", "mongodb://u:topsecretpassword@localhost/db")
    monkeypatch.setenv("GROQ_API_KEY", "another-secret-value")

    problems = config.validate_runtime_config(require_secrets=True)

    assert problems == []
    assert "topsecretpassword" not in json.dumps(problems)


def test_redaction_masks_credentials_tokens_and_uri_passwords(monkeypatch):
    monkeypatch.setenv("VIBETALKER_TEST_SECRET_TOKEN", "env-secret-value-98765")
    raw = (
        "api_key=sk-1234567890abcdefghijklmnop "
        "password: hunter2 secret_key='abc123' "
        "Authorization: Bearer abcdefghijklmnop "
        "mongodb+srv://user:verysecret@cluster.example/db "
        "gsk_1234567890abcdefghijklmnop "
        "env-secret-value-98765"
    )

    redacted = redact_sensitive_text(raw)

    for leaked in (
        "sk-1234567890abcdefghijklmnop",
        "hunter2",
        "abc123",
        "abcdefghijklmnop",
        "verysecret",
        "gsk_1234567890abcdefghijklmnop",
        "env-secret-value-98765",
    ):
        assert leaked not in redacted
    assert "[REDACTED]" in redacted


def test_logging_formatter_redacts_and_includes_context():
    formatter = _RedactingFormatter(json_output=True)
    record = logging.LogRecord(
        name="vibetalker.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="request failed api_key=sk-1234567890abcdefghijklmnop",
        args=(),
        exc_info=None,
    )

    with log_context(correlation_id="corr-1234", session_id="session-5678"):
        assert current_correlation_id() == "corr-1234"
        assert current_session_id() == "session-5678"
        payload = json.loads(formatter.format(record))

    assert current_correlation_id() == ""
    assert current_session_id() == ""
    assert payload["correlation_id"] == "corr-1234"
    assert payload["session_id"] == "session-5678"
    assert "sk-1234567890abcdefghijklmnop" not in payload["message"]
    assert "[REDACTED]" in payload["message"]


def test_optional_heavy_dependencies_are_not_imported_eagerly():
    script = (
        "import sys\n"
        "import app.tts, app.main, app.llm, app.observability.tracing\n"
        "for name in ('piper_tts', 'langdetect', 'langfuse', 'langchain_groq', "
        "'speech_recognition'):\n"
        "    assert name not in sys.modules, name\n"
        "print('lazy-ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", script],
        cwd=str(Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        timeout=60,
        shell=False,
    )

    assert result.returncode == 0, result.stderr
    assert "lazy-ok" in result.stdout
