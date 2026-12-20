from pathlib import Path

import pytest

from app.guardrails import path_validator
from app.tools import filesystem


@pytest.fixture
def isolated_workspace(tmp_path, monkeypatch):
    workspace = tmp_path.resolve()

    monkeypatch.setattr(
        path_validator,
        "WORKSPACE_ROOT",
        workspace
    )

    monkeypatch.setattr(
        filesystem,
        "WORKSPACE_ROOT",
        workspace
    )

    return workspace


def test_rejects_parent_directory_traversal(isolated_workspace):
    with pytest.raises(ValueError):
        path_validator.resolve_workspace_path("../outside.py")


def test_rejects_git_directory(isolated_workspace):
    with pytest.raises(ValueError):
        path_validator.resolve_workspace_path(".git/config")


def test_rejects_env_override_file(isolated_workspace):
    with pytest.raises(ValueError):
        path_validator.resolve_workspace_path(".env.production")


def test_rejects_private_key_file(isolated_workspace):
    with pytest.raises(ValueError):
        path_validator.resolve_workspace_path("credentials.pem")


def test_rejects_oversized_file(isolated_workspace, monkeypatch):
    monkeypatch.setattr(path_validator, "MAX_FILE_SIZE", 5)

    file_path = isolated_workspace / "large.txt"
    file_path.write_text("123456", encoding="utf-8")

    with pytest.raises(ValueError):
        path_validator.resolve_workspace_path(
            "large.txt",
            must_exist=True
        )


def test_rejects_oversized_content(monkeypatch):
    monkeypatch.setattr(path_validator, "MAX_FILE_SIZE", 5)

    with pytest.raises(ValueError):
        path_validator.validate_content_size("123456")


def test_rejects_non_string_content():
    with pytest.raises(ValueError):
        path_validator.validate_content_size(b"hello")


def test_write_file_creates_new_file(isolated_workspace):
    result = filesystem.write_file.invoke({
        "file_path": "new_file.py",
        "content": "print('Hello')"
    })

    assert "File successfully created:" in result
    assert (isolated_workspace / "new_file.py").read_text() == "print('Hello')"


def test_write_file_prevents_overwriting(isolated_workspace):
    file_path = isolated_workspace / "existing.py"
    file_path.write_text("original content", encoding="utf-8")

    result = filesystem.write_file.invoke({
        "file_path": "existing.py",
        "content": "new content"
    })

    assert "File already exists" in result
    assert file_path.read_text(encoding="utf-8") == "original content"


def test_apply_patch_modifies_matching_text(isolated_workspace):
    file_path = isolated_workspace / "program.py"
    file_path.write_text("value = 10", encoding="utf-8")

    result = filesystem.apply_patch.invoke({
        "file_path": "program.py",
        "old_text": "value = 10",
        "new_text": "value = 20"
    })

    assert "File successfully modified:" in result
    assert file_path.read_text(encoding="utf-8") == "value = 20"


def test_apply_patch_rejects_duplicate_matches(isolated_workspace):
    file_path = isolated_workspace / "program.py"
    file_path.write_text("value = 10\nvalue = 10", encoding="utf-8")

    result = filesystem.apply_patch.invoke({
        "file_path": "program.py",
        "old_text": "value = 10",
        "new_text": "value = 20"
    })

    assert "Found 2 matches" in result
    assert file_path.read_text(encoding="utf-8") == "value = 10\nvalue = 10"