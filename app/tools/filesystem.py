"""Workspace filesystem tools with atomic writes, backups, and safe search."""

from __future__ import annotations

import difflib
import fnmatch
import logging
import os
from pathlib import Path

from langchain.tools import tool

from ..config import (
    IGNORED_DIRS,
    MAX_FILE_SIZE,
    WORKSPACE_ROOT,
)
from ..guardrails import backup as backup_store
from ..guardrails.path_validator import (
    BLOCKED_DIRECTORIES,
    is_link_or_junction,
    is_sensitive_path,
    resolve_workspace_path,
    validate_content_size,
    validate_workspace_root,
)

logger = logging.getLogger(__name__)

MAX_PATCH_RESULT_CHARS = 6000


def _workspace() -> Path:
    return validate_workspace_root()


def _relative_text(path: Path) -> str:
    try:
        return path.relative_to(_workspace()).as_posix()
    except ValueError:
        return path.name


def iter_workspace_files(directory: Path):
    """Iterate safe files under a workspace directory without following links."""

    workspace = _workspace()
    directory = directory.resolve()

    blocked_dirs = {name.casefold() for name in BLOCKED_DIRECTORIES}
    blocked_dirs.update(name.casefold() for name in IGNORED_DIRS)

    for current, dirs, files in os.walk(directory, followlinks=False):
        current_path = Path(current)

        kept_dirs = []
        for folder in dirs:
            candidate = current_path / folder
            try:
                relative = candidate.relative_to(workspace)
            except ValueError:
                continue
            if (
                folder.casefold() in blocked_dirs
                or is_link_or_junction(candidate)
                or is_sensitive_path(relative)
            ):
                continue
            kept_dirs.append(folder)
        dirs[:] = kept_dirs

        for filename in files:
            candidate = current_path / filename
            try:
                relative = candidate.relative_to(workspace)
            except ValueError:
                continue
            if is_link_or_junction(candidate) or is_sensitive_path(relative):
                continue

            try:
                resolved = resolve_workspace_path(
                    candidate.relative_to(workspace).as_posix(),
                    must_exist=True,
                )
            except (ValueError, FileNotFoundError):
                continue

            if resolved.is_file():
                yield resolved


# -------------------- TOOL 1: LIST FILES --------------------


@tool
def list_files(directory: str = ".", recursive: bool = True, max_results: int = 200):
    """
    Lists files inside the selected workspace.

    Use this tool to explore project structure and discover source files.
    """

    try:
        folder = resolve_workspace_path(directory, must_exist=True)

        if not folder.is_dir():
            return "Error: Expected a directory."

        if not isinstance(recursive, bool):
            return "Error: recursive must be a boolean."

        if isinstance(max_results, bool) or not isinstance(max_results, int):
            return "Error: max_results must be an integer."

        max_results = max(1, min(max_results, 500))

        if recursive:
            files = iter_workspace_files(folder)
        else:
            direct = []
            for child in sorted(folder.iterdir()):
                try:
                    relative = child.relative_to(_workspace()).as_posix()
                    resolved = resolve_workspace_path(relative, must_exist=True)
                except (ValueError, FileNotFoundError, OSError):
                    continue
                if resolved.is_file():
                    direct.append(resolved)
            files = iter(direct)

        results = []

        for path in files:
            results.append(_relative_text(path))
            if len(results) >= max_results:
                break

        return "\n".join(results) if results else "No files found."

    except Exception as exc:
        return f"Error listing files: {exc}"


# -------------------- TOOL 2: READ FILE --------------------


@tool
def read_file(file_path: str):
    """
    Reads an existing file from the workspace.

    Use this tool to inspect source code before modifying files.
    """

    try:
        path = resolve_workspace_path(file_path, must_exist=True)

        if not path.is_file():
            return "Error: Expected a file."

        if path.stat().st_size > MAX_FILE_SIZE:
            return "Error: File is too large to read."

        return path.read_text(encoding="utf-8")

    except UnicodeDecodeError:
        return "Error: Unsupported file encoding."

    except Exception as exc:
        return f"Error reading file: {exc}"


# -------------------- TOOL 3: SEARCH CODE --------------------


@tool
def search_code(query: str, file_pattern: str = "**/*", max_results: int = 30):
    """
    Searches project files for text or code patterns.

    Use this to locate functions, classes, imports and variables.
    """

    try:
        if not isinstance(query, str) or not query.strip():
            return "Error: Search query cannot be empty."

        if len(query) > 500:
            return "Error: Search query is too long."

        if not isinstance(file_pattern, str) or not file_pattern.strip():
            return "Error: file_pattern cannot be empty."

        if len(file_pattern) > 200:
            return "Error: file_pattern is too long."

        if ".." in Path(file_pattern).parts or os.path.isabs(file_pattern):
            return "Error: file_pattern must be a relative glob inside the workspace."

        if isinstance(max_results, bool) or not isinstance(max_results, int):
            return "Error: max_results must be an integer."

        max_results = max(1, min(max_results, 100))

        workspace = _workspace()
        results = []
        query_lower = query.lower()

        files_scanned = 0

        for path in iter_workspace_files(workspace):
            files_scanned += 1

            if files_scanned > 5000:
                break

            relative_path = path.relative_to(workspace).as_posix()

            matches_pattern = (
                file_pattern in ("*", "**/*")
                or fnmatch.fnmatch(relative_path, file_pattern)
                or fnmatch.fnmatch(path.name, file_pattern)
            )

            if not matches_pattern:
                continue

            try:
                if path.stat().st_size > MAX_FILE_SIZE:
                    continue

                content = path.read_text(encoding="utf-8")

            except (UnicodeDecodeError, OSError):
                continue

            for line_number, line in enumerate(content.splitlines(), start=1):
                if query_lower in line.lower():
                    results.append(
                        f"{relative_path}:{line_number}: {line.strip()[:300]}"
                    )

                    if len(results) >= max_results:
                        return "\n".join(results)

        return (
            "\n".join(results)
            if results
            else f"No matches found for '{query}'."
        )

    except Exception as exc:
        return f"Error searching code: {exc}"


# -------------------- TOOL 4: WRITE FILE --------------------


@tool
def write_file(file_path: str, content: str):
    """
    Creates a new file inside the selected workspace.

    Use this to create new source code files and project modules.
    Never overwrites existing files.
    """

    try:
        validate_content_size(content)

        workspace = _workspace()
        path = resolve_workspace_path(file_path)

        if path.exists() or path.is_symlink():
            return "Error: File already exists. Use apply_patch instead."

        path.parent.mkdir(parents=True, exist_ok=True)

        # Validate again after creating parent directories. This catches a
        # symlink/junction planted in a newly created component.
        path = resolve_workspace_path(file_path)

        if path.exists():
            return "Error: File already exists. Use apply_patch instead."

        try:
            with path.open("x", encoding="utf-8", newline="") as file:
                file.write(content)
        except FileExistsError:
            return "Error: File already exists."
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        return f"File successfully created: {path.relative_to(workspace)}"

    except (ValueError, FileNotFoundError) as exc:
        return f"Blocked: {exc}"

    except FileExistsError:
        return "Error: File already exists."

    except Exception as exc:
        return f"Error creating file: {exc}"


# -------------------- TOOL 5: APPLY PATCH --------------------


def build_unified_diff(
    relative_path: str,
    before: str,
    after: str,
    context: int = 3,
) -> str:
    lines = list(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{relative_path}",
            tofile=f"b/{relative_path}",
            n=context,
        )
    )
    diff = "".join(lines).rstrip()
    if len(diff) > MAX_PATCH_RESULT_CHARS:
        diff = diff[:MAX_PATCH_RESULT_CHARS] + "\n... [diff truncated]"
    return diff


def preview_patch_diff(
    file_path: str,
    old_text: str,
    new_text: str,
) -> str:
    """Compute a unified diff for human approval without modifying files."""

    path = resolve_workspace_path(file_path, must_exist=True)
    if not path.is_file():
        raise ValueError("Expected a file.")

    before = backup_store.read_exact_text(path)
    if not isinstance(old_text, str) or not old_text:
        raise ValueError("old_text cannot be empty.")
    if not isinstance(new_text, str):
        raise ValueError("new_text must be a string.")

    count = before.count(old_text)
    if count != 1:
        raise ValueError(
            "Patch preview unavailable: old_text must match exactly once."
        )

    after = before.replace(old_text, new_text, 1)
    return build_unified_diff(_relative_text(path), before, after)


@tool
def apply_patch(file_path: str, old_text: str, new_text: str):
    """
    Modifies an existing file using exact text replacement.

    old_text must match exactly one occurrence.
    A backup and unified diff are stored so the change can be rolled back.
    """

    try:
        workspace = _workspace()
        path = resolve_workspace_path(file_path, must_exist=True)

        if not path.is_file():
            return "Error: Expected a file."

        if path.stat().st_size > MAX_FILE_SIZE:
            return "Error: File is too large."

        if not isinstance(old_text, str) or not old_text:
            return "Error: old_text cannot be empty."

        if not isinstance(new_text, str):
            return "Error: new_text must be a string."

        validate_content_size(new_text)

        content = backup_store.read_exact_text(path)

        count = content.count(old_text)

        if count == 0:
            return "Patch failed: Original text was not found."

        if count > 1:
            return (
                f"Patch failed: Found {count} matches. "
                "Provide more specific text."
            )

        updated_content = content.replace(old_text, new_text, 1)

        validate_content_size(updated_content)

        if updated_content == content:
            return "Patch skipped: No changes required."

        relative = path.relative_to(workspace).as_posix()

        record = backup_store.save_backup(
            workspace_root=workspace,
            relative_path=relative,
            before_bytes=content.encode("utf-8"),
            after_bytes=updated_content.encode("utf-8"),
            kind="patch",
        )

        try:
            backup_store.atomic_write_bytes(
                path,
                updated_content.encode("utf-8"),
            )
        except Exception:
            backup_store.delete_backup(record.backup_id)
            raise

        diff = build_unified_diff(relative, content, updated_content)

        parts = [
            f"File successfully modified: {relative}",
            f"Backup ID: {record.backup_id}",
        ]
        if diff:
            parts.append("--- diff ---")
            parts.append(diff)
        return "\n".join(parts)

    except FileNotFoundError:
        return f"Error: File does not exist: {file_path}"

    except ValueError as exc:
        return f"Blocked: {exc}"

    except Exception as exc:
        return f"Error applying patch: {exc}"


# -------------------- TOOL 6: ROLLBACK PATCH --------------------


@tool
def rollback_patch(backup_id: str):
    """
    Restores a file from a previously created patch backup.

    Refuses to roll back when the file has changed since the patch was applied.
    Requires human approval.
    """

    try:
        workspace = _workspace()
        path, record = backup_store.rollback_backup(backup_id, workspace)
        relative = path.relative_to(workspace).as_posix()
        return (
            f"File successfully restored: {relative}\n"
            f"Rolled back backup ID: {record.backup_id}"
        )
    except FileNotFoundError as exc:
        return f"Error: {exc}"
    except ValueError as exc:
        return f"Blocked: {exc}"
    except Exception as exc:
        return f"Error rolling back patch: {exc}"
