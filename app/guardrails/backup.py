"""Secure backup store and rollback support for file patches."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .path_validator import resolve_workspace_path

_BACKUP_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def backup_root() -> Path:
    configured = os.getenv("VIBETALKER_BACKUP_DIR", "").strip()
    root = (
        Path(configured).expanduser().resolve()
        if configured
        else Path(tempfile.gettempdir()) / "vibetalker_backups"
    )
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_exact_text(path: Path) -> str:
    """Read UTF-8 text without altering line endings."""

    with path.open("r", encoding="utf-8", newline="") as file:
        return file.read()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically replace a file, preserving its permissions where possible."""

    parent = path.parent
    if not parent.is_dir():
        raise FileNotFoundError("Target directory does not exist.")

    existing_mode: int | None = None
    try:
        existing_mode = path.stat().st_mode
    except OSError:
        existing_mode = None

    fd, temp_name = tempfile.mkstemp(prefix=".vibetalker-", dir=str(parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as temp_file:
            temp_file.write(data)
            temp_file.flush()
            os.fsync(temp_file.fileno())

        if existing_mode is not None and os.name != "nt":
            try:
                os.chmod(temp_path, existing_mode & 0o7777)
            except OSError:
                pass

        os.replace(temp_path, path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@dataclass
class BackupRecord:
    backup_id: str
    workspace_root: str
    relative_path: str
    before_sha256: str
    after_sha256: str
    created_at: float
    kind: str = "patch"


def _record_dir(backup_id: str) -> Path:
    if not isinstance(backup_id, str) or not _BACKUP_ID_PATTERN.fullmatch(backup_id):
        raise ValueError("Invalid backup identifier.")
    return backup_root() / backup_id


def save_backup(
    workspace_root: Path,
    relative_path: str,
    before_bytes: bytes,
    after_bytes: bytes,
    *,
    kind: str = "patch",
) -> BackupRecord:
    workspace_root = workspace_root.resolve()
    backup_id = uuid.uuid4().hex
    directory = _record_dir(backup_id)
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)

    record = BackupRecord(
        backup_id=backup_id,
        workspace_root=str(workspace_root),
        relative_path=relative_path.replace("\\", "/"),
        before_sha256=sha256_bytes(before_bytes),
        after_sha256=sha256_bytes(after_bytes),
        created_at=time.time(),
        kind=kind,
    )

    try:
        original_path = directory / "original.bin"
        with original_path.open("wb") as file:
            file.write(before_bytes)
        try:
            os.chmod(original_path, 0o600)
        except OSError:
            pass

        metadata_path = directory / "metadata.json"
        with metadata_path.open("w", encoding="utf-8") as file:
            json.dump(record.__dict__, file)
        try:
            os.chmod(metadata_path, 0o600)
        except OSError:
            pass
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise

    return record


def delete_backup(backup_id: str) -> None:
    try:
        directory = _record_dir(backup_id)
    except ValueError:
        return
    shutil.rmtree(directory, ignore_errors=True)


def load_backup(backup_id: str) -> BackupRecord:
    directory = _record_dir(backup_id)
    metadata_path = directory / "metadata.json"
    if not metadata_path.is_file():
        raise FileNotFoundError("Backup record was not found.")

    try:
        with metadata_path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError) as exc:
        raise ValueError("Backup metadata could not be read.") from exc

    required = {
        "backup_id",
        "workspace_root",
        "relative_path",
        "before_sha256",
        "after_sha256",
        "created_at",
    }
    if not isinstance(data, dict) or not required.issubset(data):
        raise ValueError("Backup metadata is incomplete.")

    if data["backup_id"] != backup_id:
        raise ValueError("Backup metadata identifier mismatch.")

    return BackupRecord(**data)


def rollback_backup(backup_id: str, workspace_root: Path) -> tuple[Path, BackupRecord]:
    """Restore a backed-up file after verifying it has not changed."""

    record = load_backup(backup_id)
    workspace_root = workspace_root.resolve()

    if Path(record.workspace_root).resolve() != workspace_root:
        raise ValueError("Backup belongs to a different workspace.")

    path = resolve_workspace_path(
        record.relative_path,
        must_exist=True,
        workspace_root=workspace_root,
    )
    if not path.is_file():
        raise ValueError("Backup target is no longer a regular file.")

    directory = _record_dir(backup_id)
    original_path = directory / "original.bin"
    if not original_path.is_file():
        raise FileNotFoundError("Backup payload is missing.")

    current_bytes = path.read_bytes()
    if sha256_bytes(current_bytes) != record.after_sha256:
        raise ValueError(
            "The file has changed since the patch was applied; "
            "rollback refused to preserve newer user changes."
        )

    original_bytes = original_path.read_bytes()
    if sha256_bytes(original_bytes) != record.before_sha256:
        raise ValueError("Backup integrity check failed.")

    atomic_write_bytes(path, original_bytes)
    return path, record


def cleanup_old_backups(max_age_seconds: int = 7 * 24 * 60 * 60) -> int:
    """Remove expired backup records; returns number of records removed."""

    root = backup_root()
    cutoff = time.time() - max_age_seconds
    removed = 0
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0

    for entry in entries:
        if not entry.is_dir() or entry.is_symlink():
            continue
        if not _BACKUP_ID_PATTERN.fullmatch(entry.name):
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed
