
from pathlib import Path

from ..config import (
    WORKSPACE_ROOT,
    SENSITIVE_FILES,
    MAX_FILE_SIZE
)

BLOCKED_DIRECTORIES = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__"
}

SENSITIVE_SUFFIXES = {
    ".pem",
    ".key",
    ".p12",
    ".pfx"
}


def is_sensitive_path(path: Path) -> bool:
    """Check whether a path contains protected files or directories."""

    parts = [part.casefold() for part in path.parts]
    sensitive_names = {
        name.casefold() for name in SENSITIVE_FILES
    }

    for part in parts:
        if part in BLOCKED_DIRECTORIES:
            return True

        if part in sensitive_names or part.startswith(".env."):
            return True

    return path.suffix.casefold() in SENSITIVE_SUFFIXES


def is_link_or_junction(path: Path) -> bool:
    """Detect symbolic links and Windows directory junctions."""

    if path.is_symlink():
        return True

    is_junction = getattr(path, "is_junction", None)

    return bool(callable(is_junction) and is_junction())


def resolve_workspace_path(
    file_path: str,
    must_exist: bool = False
) -> Path:
    """
    Resolve a path while enforcing workspace restrictions.

    Prevents:
    - Parent-directory traversal.
    - Access outside the workspace.
    - Access through symbolic links and junctions.
    - Access to sensitive files and protected directories.
    """

    if not isinstance(file_path, str) or not file_path.strip():
        raise ValueError("Invalid or empty file path.")

    if "\x00" in file_path:
        raise ValueError("Invalid file path.")

    raw_path = Path(file_path).expanduser()

    if ".." in raw_path.parts:
        raise ValueError("Parent-directory traversal is not allowed.")

    if not raw_path.is_absolute():
        raw_path = WORKSPACE_ROOT / raw_path

    candidate = raw_path.absolute()

    try:
        relative_path = candidate.relative_to(WORKSPACE_ROOT)
    except ValueError:
        raise ValueError("Access denied: path is outside workspace.")

    # Check every existing path component before resolving it.
    current = WORKSPACE_ROOT

    for part in relative_path.parts:
        current = current / part

        if is_link_or_junction(current):
            raise ValueError("Access denied: symbolic links are blocked.")

    if is_sensitive_path(relative_path):
        raise ValueError("Access denied: protected path.")

    resolved_path = candidate.resolve(strict=False)

    try:
        resolved_path.relative_to(WORKSPACE_ROOT)
    except ValueError:
        raise ValueError("Access denied: resolved path is outside workspace.")

    if must_exist and not resolved_path.exists():
        raise FileNotFoundError(
            f"File or directory does not exist: {file_path}"
        )

    if resolved_path.exists() and resolved_path.is_file():
        if resolved_path.stat().st_size > MAX_FILE_SIZE:
            raise ValueError("File exceeds the maximum allowed size.")

    return resolved_path


def validate_content_size(content: str):
    """Prevent excessively large generated files."""

    if not isinstance(content, str):
        raise ValueError("File content must be a string.")

    size = len(content.encode("utf-8"))

    if size > MAX_FILE_SIZE:
        raise ValueError(
            f"Content exceeds the {MAX_FILE_SIZE} byte limit."
        )
