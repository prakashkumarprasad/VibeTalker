
import os
import fnmatch
from pathlib import Path
from langchain.tools import tool

from ..config import (
    WORKSPACE_ROOT,
    IGNORED_DIRS,
    SENSITIVE_FILES,
    MAX_FILE_SIZE
)


# -------------------- HELPER FUNCTIONS --------------------

def resolve_workspace_path(file_path: str):
    """Resolve a path and prevent access outside the workspace."""

    path = Path(file_path).expanduser()

    if not path.is_absolute():
        path = WORKSPACE_ROOT / path

    path = path.resolve()

    try:
        path.relative_to(WORKSPACE_ROOT)
    except ValueError:
        raise ValueError("Access denied: path is outside the workspace.")

    return path


def is_sensitive_file(path: Path):
    """Identify potentially sensitive files."""

    name = path.name.lower()

    return (
        name in SENSITIVE_FILES
        or name.startswith(".env.")
        or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}
    )


def iter_workspace_files(directory: Path):
    """Iterate through workspace files while skipping ignored directories."""

    for current, dirs, files in os.walk(directory, followlinks=False):

        dirs[:] = [
            folder for folder in dirs
            if folder not in IGNORED_DIRS
            and not (Path(current) / folder).is_symlink()
        ]

        for filename in files:
            path = Path(current) / filename

            try:
                path = resolve_workspace_path(str(path))
            except ValueError:
                continue

            if path.is_file() and not is_sensitive_file(path):
                yield path


# -------------------- TOOL 1: LIST FILES --------------------

@tool
def list_files(directory: str = ".", recursive: bool = True, max_results: int = 200):
    """
    Lists files inside the selected workspace.

    Use this tool to explore project structure and discover source files.
    """

    try:
        folder = resolve_workspace_path(directory)

        if not folder.exists() or not folder.is_dir():
            return "Error: Directory does not exist."

        max_results = max(1, min(max_results, 500))

        if recursive:
            files = iter_workspace_files(folder)
        else:
            files = (
                path for path in folder.iterdir()
                if path.is_file()
            )

        results = []

        for path in files:

            try:
                path = resolve_workspace_path(str(path))
            except ValueError:
                continue

            if path.is_file() and not is_sensitive_file(path):
                results.append(
                    str(path.relative_to(WORKSPACE_ROOT))
                )

            if len(results) >= max_results:
                break

        return "\n".join(results) if results else "No files found."

    except Exception as e:
        return f"Error listing files: {str(e)}"


# -------------------- TOOL 2: READ FILE --------------------

@tool
def read_file(file_path: str):
    """
    Reads an existing file from the workspace.

    Use this tool to inspect source code before modifying files.
    """

    try:
        path = resolve_workspace_path(file_path)

        if not path.exists() or not path.is_file():
            return "Error: File does not exist."

        if is_sensitive_file(path):
            return "Access denied: Sensitive file."

        if path.stat().st_size > MAX_FILE_SIZE:
            return "Error: File is too large to read."

        return path.read_text(encoding="utf-8")

    except UnicodeDecodeError:
        return "Error: Unsupported file encoding."

    except Exception as e:
        return f"Error reading file: {str(e)}"


# -------------------- TOOL 3: SEARCH CODE --------------------

@tool
def search_code(query: str, file_pattern: str = "**/*", max_results: int = 30):
    """
    Searches project files for text or code patterns.

    Use this to locate functions, classes, imports and variables.
    """

    try:
        if not query.strip():
            return "Error: Search query cannot be empty."

        max_results = max(1, min(max_results, 100))

        results = []
        query_lower = query.lower()

        files_scanned = 0

        for path in iter_workspace_files(WORKSPACE_ROOT):

            files_scanned += 1

            if files_scanned > 5000:
                break

            relative_path = path.relative_to(WORKSPACE_ROOT).as_posix()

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

        return "\n".join(results) if results else f"No matches found for '{query}'."

    except Exception as e:
        return f"Error searching code: {str(e)}"


# -------------------- TOOL 4: WRITE FILE --------------------

@tool
def write_file(file_path: str, content: str):
    """
    Creates a new file inside the selected workspace.

    Use this to create new source code files and project modules.
    Never overwrites existing files.
    """

    try:
        path = resolve_workspace_path(file_path)

        if is_sensitive_file(path):
            return "Error: Writing sensitive files is not allowed."

        if len(content.encode("utf-8")) > MAX_FILE_SIZE:
            return "Error: File content exceeds the 1 MB limit."

        if path.exists():
            return "Error: File already exists. Use apply_patch instead."

        path.parent.mkdir(parents=True, exist_ok=True)

        with path.open("x", encoding="utf-8") as file:
            file.write(content)

        return f"File successfully created: {path.relative_to(WORKSPACE_ROOT)}"

    except FileExistsError:
        return "Error: File already exists."

    except Exception as e:
        return f"Error creating file: {str(e)}"


# -------------------- TOOL 5: APPLY PATCH --------------------

@tool
def apply_patch(file_path: str, old_text: str, new_text: str):
    """
    Modifies an existing file using exact text replacement.

    old_text must match exactly one occurrence.
    Use this tool to fix bugs and modify existing code.
    """

    try:
        path = resolve_workspace_path(file_path)

        if not path.exists() or not path.is_file():
            return "Error: File does not exist."

        if is_sensitive_file(path):
            return "Access denied: Cannot modify sensitive files."

        if path.stat().st_size > MAX_FILE_SIZE:
            return "Error: File is too large."

        if not old_text:
            return "Error: old_text cannot be empty."

        content = path.read_text(encoding="utf-8")

        count = content.count(old_text)

        if count == 0:
            return "Patch failed: Original text was not found."

        if count > 1:
            return f"Patch failed: Found {count} matches. Provide more specific text."

        updated_content = content.replace(old_text, new_text, 1)

        if len(updated_content.encode("utf-8")) > MAX_FILE_SIZE:
            return "Error: Updated file exceeds the 1 MB limit."

        path.write_text(updated_content, encoding="utf-8")

        return f"File successfully modified: {path.relative_to(WORKSPACE_ROOT)}"

    except Exception as e:
        return f"Error applying patch: {str(e)}"
