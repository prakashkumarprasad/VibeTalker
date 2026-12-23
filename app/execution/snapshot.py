"""Secure workspace snapshot preparation for isolated execution."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from ..guardrails.path_validator import (
    BLOCKED_DIRECTORIES,
    is_link_or_junction,
    is_sensitive_path,
    validate_workspace_root,
)

# Large model assets are not needed to compile or run source projects.
_SNAPSHOT_IGNORED_TOP_LEVEL = {"models", ".vibetalker"}


class SnapshotError(RuntimeError):
    """Raised when a safe workspace snapshot cannot be created."""


def create_workspace_snapshot(
    workspace: Path,
    destination: Path,
    *,
    max_bytes: int,
    max_files: int,
) -> Path:
    """Copy safe workspace files into ``destination``.

    Sensitive files, ignored directories, symlinks/junctions, and common heavy
    directories are excluded. Limits prevent accidental denial of service while
    copying a very large project.
    """

    workspace = validate_workspace_root(workspace)
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=False)

    blocked = {name.casefold() for name in BLOCKED_DIRECTORIES}
    blocked.update(name.casefold() for name in _SNAPSHOT_IGNORED_TOP_LEVEL)

    total_bytes = 0
    total_files = 0

    for current, dirs, files in os.walk(workspace, followlinks=False):
        current_path = Path(current)
        relative_current = current_path.relative_to(workspace)

        kept: list[str] = []
        for folder in dirs:
            candidate = current_path / folder
            try:
                relative = candidate.relative_to(workspace)
            except ValueError:
                continue
            if (
                folder.casefold() in blocked
                or (relative.parts and relative.parts[0].casefold() in blocked)
                or is_link_or_junction(candidate)
                or is_sensitive_path(relative)
            ):
                continue
            kept.append(folder)
        dirs[:] = kept

        target_dir = destination / relative_current
        target_dir.mkdir(parents=True, exist_ok=True)

        for filename in files:
            source = current_path / filename
            try:
                relative = source.relative_to(workspace)
            except ValueError:
                continue

            if (
                is_link_or_junction(source)
                or is_sensitive_path(relative)
                or not source.is_file()
            ):
                continue

            try:
                size = source.stat().st_size
            except OSError:
                continue

            total_files += 1
            total_bytes += size
            if total_files > max_files:
                raise SnapshotError(
                    f"Workspace contains more than {max_files} files; "
                    "reduce the project or increase VIBETALKER_SNAPSHOT_MAX_FILES."
                )
            if total_bytes > max_bytes:
                raise SnapshotError(
                    "Workspace is too large to snapshot safely; "
                    "increase VIBETALKER_SNAPSHOT_MAX_BYTES or reduce the project."
                )

            target = target_dir / filename
            try:
                # copyfile copies raw bytes and preserves line endings exactly.
                shutil.copyfile(source, target)
            except OSError as exc:
                raise SnapshotError(
                    f"Could not copy workspace file '{relative.as_posix()}': {exc}"
                ) from exc

    return destination
