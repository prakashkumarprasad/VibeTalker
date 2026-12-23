"""Workspace sandboxing and path validation.

The validator is intentionally conservative: all paths are resolved relative
to an absolute workspace root, symlinks and junctions are rejected, and common
Windows path tricks such as alternate data streams and reserved device names
are blocked.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable

from ..config import (
    IGNORED_DIRS,
    MAX_FILE_SIZE,
    SENSITIVE_EXCEPTIONS,
    SENSITIVE_FILES,
    WORKSPACE_ROOT,
)

BLOCKED_DIRECTORIES = set(IGNORED_DIRS) | {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".docker",
}

SENSITIVE_SUFFIXES = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".kdbx",
}

_WINDOWS_RESERVED = re.compile(
    r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.IGNORECASE
)
_MAX_PATH_LENGTH = 4096


def is_link_or_junction(path: Path) -> bool:
    """Detect symbolic links and Windows directory junctions."""

    try:
        if path.is_symlink():
            return True
    except OSError:
        return True

    is_junction = getattr(path, "is_junction", None)
    try:
        return bool(callable(is_junction) and is_junction())
    except OSError:
        return True


def is_sensitive_path(path: Path) -> bool:
    """Check whether a path contains protected files or directories."""

    parts = [part.casefold() for part in Path(path).parts if part not in {"", ".", os.sep}]
    sensitive_names = {name.casefold() for name in SENSITIVE_FILES}
    exceptions = {name.casefold() for name in SENSITIVE_EXCEPTIONS}

    for part in parts:
        if part in exceptions:
            continue

        if part in BLOCKED_DIRECTORIES:
            return True

        if part in sensitive_names or part.startswith(".env."):
            return True

    suffix = Path(path).suffix.casefold()
    if suffix in SENSITIVE_SUFFIXES and Path(path).name.casefold() not in exceptions:
        return True

    return False


def _is_within_workspace(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        pass

    # Windows paths are case-insensitive; compare normalized strings too.
    if os.name == "nt":
        try:
            p = os.path.normcase(os.path.abspath(str(path)))
            r = os.path.normcase(os.path.abspath(str(root)))
            return os.path.commonpath([p, r]) == r
        except ValueError:
            return False
    return False


def _reject_unsafe_relative_parts(relative_path: Path) -> None:
    for part in relative_path.parts:
        if part in {"", ".", ".."}:
            if part == "..":
                raise ValueError("Parent-directory traversal is not allowed.")
            continue

        if "\x00" in part:
            raise ValueError("Invalid file path.")

        if os.name == "nt":
            if ":" in part:
                raise ValueError(
                    "Windows alternate data streams and drive-relative paths are blocked."
                )
            if _WINDOWS_RESERVED.match(part):
                raise ValueError("Windows reserved device names are blocked.")

        if len(part) > 255:
            raise ValueError("A path component is too long.")


def validate_workspace_root(root: Path | None = None) -> Path:
    """Validate the configured workspace root itself."""

    workspace = (root if root is not None else WORKSPACE_ROOT).expanduser().resolve()

    if not workspace.exists() or not workspace.is_dir():
        raise ValueError("Workspace root does not exist or is not a directory.")

    if workspace == workspace.parent:
        raise ValueError("Workspace root cannot be a filesystem root.")

    return workspace


def resolve_workspace_path(
    file_path: str,
    must_exist: bool = False,
    *,
    workspace_root: Path | None = None,
) -> Path:
    """Resolve a path while enforcing workspace restrictions.

    Prevents:
    - Parent-directory traversal and invalid path characters.
    - Access outside the workspace.
    - Access through symbolic links and junctions.
    - Access to sensitive files and protected directories.
    - Reading files above the configured size limit.
    """

    if not isinstance(file_path, str) or not file_path.strip():
        raise ValueError("Invalid or empty file path.")

    if "\x00" in file_path:
        raise ValueError("Invalid file path.")

    if len(file_path) > _MAX_PATH_LENGTH:
        raise ValueError("File path is too long.")

    workspace = validate_workspace_root(workspace_root)

    raw_path = Path(file_path).expanduser()

    if ".." in raw_path.parts:
        raise ValueError("Parent-directory traversal is not allowed.")

    if not raw_path.is_absolute():
        raw_path = workspace / raw_path

    candidate = raw_path.absolute()

    if not _is_within_workspace(candidate, workspace):
        raise ValueError("Access denied: path is outside workspace.")

    try:
        relative_path = candidate.relative_to(workspace)
    except ValueError:
        # Required for case-insensitive path normalization on Windows.
        if os.name != "nt":
            raise ValueError("Access denied: path is outside workspace.")
        try:
            relative_path = Path(
                os.path.relpath(str(candidate), str(workspace))
            )
        except ValueError as exc:
            raise ValueError("Access denied: path is outside workspace.") from exc
        if relative_path.parts and relative_path.parts[0] == "..":
            raise ValueError("Access denied: path is outside workspace.")

    _reject_unsafe_relative_parts(relative_path)

    # Check every existing path component before resolving it. Nonexistent
    # components are checked again after creation by the caller's atomic write.
    current = workspace
    for part in relative_path.parts:
        current = current / part

        if is_link_or_junction(current):
            raise ValueError("Access denied: symbolic links are blocked.")

    if is_sensitive_path(relative_path):
        raise ValueError("Access denied: protected path.")

    try:
        resolved_path = candidate.resolve(strict=False)
    except OSError as exc:
        raise ValueError("Path could not be resolved safely.") from exc

    if not _is_within_workspace(resolved_path, workspace):
        raise ValueError("Access denied: resolved path is outside workspace.")

    if is_sensitive_path(resolved_path.relative_to(workspace)):
        raise ValueError("Access denied: protected path.")

    if is_link_or_junction(resolved_path):
        raise ValueError("Access denied: symbolic links are blocked.")

    if must_exist and not resolved_path.exists():
        raise FileNotFoundError(
            f"File or directory does not exist: {file_path}"
        )

    if resolved_path.exists() and resolved_path.is_file():
        try:
            size = resolved_path.stat().st_size
        except OSError as exc:
            raise ValueError("File could not be inspected safely.") from exc

        if size > MAX_FILE_SIZE:
            raise ValueError("File exceeds the maximum allowed size.")

    return resolved_path


def validate_content_size(content: str) -> None:
    """Prevent excessively large generated files."""

    if not isinstance(content, str):
        raise ValueError("File content must be a string.")

    size = len(content.encode("utf-8"))

    if size > MAX_FILE_SIZE:
        raise ValueError(
            f"Content exceeds the {MAX_FILE_SIZE} byte limit."
        )


def iter_safe_relative_files(workspace: Path) -> Iterable[Path]:
    """Yield safe files relative to workspace without following links.

    Used by workspace snapshotting and search utilities. Callers should still
    validate individual paths with resolve_workspace_path when operating on
    them.
    """

    workspace = validate_workspace_root(workspace)
    blocked = {name.casefold() for name in BLOCKED_DIRECTORIES}

    for current, dirs, files in os.walk(workspace, followlinks=False):
        current_path = Path(current)

        kept_dirs = []
        for folder in dirs:
            candidate = current_path / folder
            if (
                folder.casefold() in blocked
                or is_link_or_junction(candidate)
                or is_sensitive_path(candidate.relative_to(workspace))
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
            if candidate.is_file():
                yield relative
