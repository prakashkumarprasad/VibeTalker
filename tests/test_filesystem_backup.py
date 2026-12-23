import os
import re
import time
from pathlib import Path

import pytest

from app.guardrails import backup as backup_store
from app.guardrails import path_validator
from app.tools import filesystem


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    root.mkdir(exist_ok=True)

    monkeypatch.setattr(path_validator, "WORKSPACE_ROOT", root)
    monkeypatch.setattr(filesystem, "WORKSPACE_ROOT", root)
    monkeypatch.setenv(
        "VIBETALKER_BACKUP_DIR", str(tmp_path / "backups")
    )
    return root


def _backup_id(result: str) -> str:
    match = re.search(r"(?m)^Backup ID:\s*([0-9a-f]{32})$", result)
    assert match, result
    return match.group(1)


def test_apply_patch_preserves_crlf_and_creates_restorable_backup(workspace):
    target = workspace / "program.py"
    original = b"value = 1\r\nother = 2\r\n"
    target.write_bytes(original)

    result = filesystem.apply_patch.invoke(
        {
            "file_path": "program.py",
            "old_text": "value = 1",
            "new_text": "value = 10",
        }
    )

    assert result.startswith("File successfully modified: program.py\n")
    assert "--- diff ---" in result
    assert target.read_bytes() == b"value = 10\r\nother = 2\r\n"
    backup_id = _backup_id(result)

    restored = filesystem.rollback_patch.invoke({"backup_id": backup_id})

    assert restored.startswith("File successfully restored: program.py\n")
    assert target.read_bytes() == original


def test_apply_patch_rejects_noop_missing_and_ambiguous(workspace):
    target = workspace / "program.py"
    target.write_text("x = 1\n", encoding="utf-8")

    noop = filesystem.apply_patch.invoke(
        {"file_path": "program.py", "old_text": "x = 1", "new_text": "x = 1"}
    )
    assert "Patch skipped" in noop
    assert target.read_text(encoding="utf-8") == "x = 1\n"

    target.write_text("x = 1\nx = 1\n", encoding="utf-8")
    duplicate = filesystem.apply_patch.invoke(
        {"file_path": "program.py", "old_text": "x = 1", "new_text": "x = 2"}
    )
    assert "Found 2 matches" in duplicate
    assert target.read_text(encoding="utf-8") == "x = 1\nx = 1\n"

    missing = filesystem.apply_patch.invoke(
        {"file_path": "program.py", "old_text": "missing", "new_text": "x"}
    )
    assert "Original text was not found" in missing


def test_rollback_refuses_when_file_changed_after_patch(workspace):
    target = workspace / "program.py"
    target.write_text("value = 1\n", encoding="utf-8")
    result = filesystem.apply_patch.invoke(
        {
            "file_path": "program.py",
            "old_text": "value = 1",
            "new_text": "value = 2",
        }
    )
    backup_id = _backup_id(result)

    target.write_text("value = 999\n", encoding="utf-8")
    refusal = filesystem.rollback_patch.invoke({"backup_id": backup_id})

    assert refusal.startswith("Blocked:")
    assert "changed since the patch" in refusal
    assert target.read_text(encoding="utf-8") == "value = 999\n"


def test_rollback_refuses_tampered_backup_payload(workspace, tmp_path):
    target = workspace / "program.py"
    target.write_text("value = 1\n", encoding="utf-8")
    result = filesystem.apply_patch.invoke(
        {
            "file_path": "program.py",
            "old_text": "value = 1",
            "new_text": "value = 2",
        }
    )
    backup_id = _backup_id(result)
    original = tmp_path / "backups" / backup_id / "original.bin"
    original.write_bytes(b"tampered")

    refusal = filesystem.rollback_patch.invoke({"backup_id": backup_id})

    assert "integrity check failed" in refusal
    assert target.read_text(encoding="utf-8") == "value = 2\n"


def test_rollback_rejects_invalid_id_and_wrong_workspace(
    workspace, tmp_path, monkeypatch
):
    target = workspace / "program.py"
    target.write_text("value = 1\n", encoding="utf-8")
    result = filesystem.apply_patch.invoke(
        {
            "file_path": "program.py",
            "old_text": "value = 1",
            "new_text": "value = 2",
        }
    )
    backup_id = _backup_id(result)

    invalid = filesystem.rollback_patch.invoke(
        {"backup_id": "../../outside"}
    )
    assert "Invalid backup identifier" in invalid

    other = tmp_path / "other"
    other.mkdir()
    (other / "program.py").write_text("value = 2\n", encoding="utf-8")
    monkeypatch.setattr(path_validator, "WORKSPACE_ROOT", other)
    monkeypatch.setattr(filesystem, "WORKSPACE_ROOT", other)

    wrong = filesystem.rollback_patch.invoke({"backup_id": backup_id})
    assert wrong.startswith("Blocked:")
    assert "different workspace" in wrong


def test_cleanup_old_backups_removes_expired_records(workspace):
    target = workspace / "program.py"
    target.write_text("value = 1\n", encoding="utf-8")
    result = filesystem.apply_patch.invoke(
        {
            "file_path": "program.py",
            "old_text": "value = 1",
            "new_text": "value = 2",
        }
    )
    backup_id = _backup_id(result)
    directory = workspace / "backups" / backup_id
    old_time = time.time() - 60
    os.utime(directory, (old_time, old_time))

    removed = backup_store.cleanup_old_backups(max_age_seconds=1)

    assert removed == 1
    assert not directory.exists()


def test_write_file_preserves_line_endings_and_is_exclusive(workspace):
    result = filesystem.write_file.invoke(
        {"file_path": "nested/new.txt", "content": "a\r\nb\r\n"}
    )

    assert result.startswith("File successfully created: ")
    assert "nested" in result and "new.txt" in result
    target = workspace / "nested" / "new.txt"
    assert target.read_bytes() == b"a\r\nb\r\n"

    overwrite = filesystem.write_file.invoke(
        {"file_path": "nested/new.txt", "content": "changed"}
    )
    assert "already exists" in overwrite.lower()
    assert target.read_bytes() == b"a\r\nb\r\n"


def test_path_validator_blocks_sensitive_dirs_suffixes_and_tricks(workspace):
    for blocked in (
        ".env",
        ".env.production",
        "server.pem",
        "cert.p12",
        "id_rsa",
        ".ssh/config",
        ".aws/credentials",
        ".docker/config.json",
        "credentials.json",
        ".git/config",
        "node_modules/pkg/index.js",
        "build/output.txt",
    ):
        with pytest.raises(ValueError):
            path_validator.resolve_workspace_path(blocked)

    # The documented template remains editable.
    allowed = path_validator.resolve_workspace_path(".env.example")
    assert allowed.name == ".env.example"

    with pytest.raises(ValueError):
        path_validator.resolve_workspace_path("ok\x00.txt")

    if os.name == "nt":
        with pytest.raises(ValueError):
            path_validator.resolve_workspace_path("CON.txt")
        with pytest.raises(ValueError):
            path_validator.resolve_workspace_path("file.txt:stream")


def test_search_and_listing_skip_sensitive_and_ignored_paths(workspace):
    (workspace / "visible.py").write_text(
        "needle = 1\n", encoding="utf-8"
    )
    (workspace / ".env").write_text("needle = secret\n", encoding="utf-8")
    (workspace / "node_modules").mkdir()
    (workspace / "node_modules" / "dep.js").write_text(
        "needle = 2\n", encoding="utf-8"
    )
    (workspace / "secret.pem").write_text("needle = 3\n", encoding="utf-8")

    search = filesystem.search_code.invoke({"query": "needle"})
    assert "visible.py" in search
    assert ".env" not in search
    assert "node_modules" not in search
    assert "secret.pem" not in search

    listed = filesystem.list_files.invoke({"directory": "."})
    assert "visible.py" in listed
    assert ".env" not in listed
    assert "node_modules" not in listed
    assert "secret.pem" not in listed


def test_preview_patch_diff_is_read_only(workspace):
    target = workspace / "program.py"
    target.write_text("value = 1\n", encoding="utf-8")

    diff = filesystem.preview_patch_diff(
        "program.py", "value = 1", "value = 2"
    )

    assert "-value = 1" in diff
    assert "+value = 2" in diff
    assert target.read_text(encoding="utf-8") == "value = 1\n"
