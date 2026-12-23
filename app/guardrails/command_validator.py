"""Command construction for host-independent operations.

The production execution tools now route generated code through the isolated
execution backend. This module remains the central allowlist validator for
legacy/host-safe command construction and for unit tests.
"""

from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path

MAX_STDIN_BYTES = 64 * 1024

NODE_SUFFIXES = {".js", ".mjs", ".cjs"}
_JAVA_ENTRY_PATTERN = re.compile(
    r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*$"
)


def validate_timeout(timeout_seconds: int, maximum: int) -> int:
    """Validate execution timeout."""

    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int):
        raise ValueError("Timeout must be an integer.")

    if not 1 <= timeout_seconds <= maximum:
        raise ValueError(f"Timeout must be between 1 and {maximum} seconds.")

    return timeout_seconds


def validate_input_text(input_text: str) -> str:
    """Validate input passed to a program."""

    if not isinstance(input_text, str):
        raise ValueError("Program input must be a string.")

    if len(input_text.encode("utf-8")) > MAX_STDIN_BYTES:
        raise ValueError("Program input exceeds the 64 KB limit.")

    if "\x00" in input_text:
        raise ValueError("Program input cannot contain null bytes.")

    return input_text


def require_executable(name: str) -> str:
    """Return the full path of a required compiler/runtime."""

    executable = shutil.which(name)

    if not executable:
        raise ValueError(f"{name} is not installed or not on PATH.")

    return executable


def require_build_dir(build_dir) -> Path:
    """Build directories are created by VibeTalker in a temp folder."""

    if not isinstance(build_dir, Path) or not build_dir.is_absolute():
        raise ValueError("Build directory must be an absolute path.")

    # Ensure the path has no traversal components and is a directory.
    if ".." in build_dir.parts:
        raise ValueError("Build directory cannot contain traversal components.")

    # Accept temp locations only; this prevents using arbitrary host folders.
    temp_roots = {
        Path(tempfile.gettempdir()).resolve(),
    }
    resolved = build_dir.resolve()
    try:
        if not any(
            resolved == root or root in resolved.parents
            for root in temp_roots
        ):
            raise ValueError("Build directory must be inside the system temp folder.")
    except OSError as exc:
        raise ValueError("Build directory could not be validated.") from exc

    return resolved


def build_output_path(build_dir: Path) -> Path:
    """Return the executable path for compiled C/C++ programs."""

    name = "program.exe" if sys.platform == "win32" else "program"

    return build_dir / name


def build_allowed_command(
    operation: str,
    target: Path,
    build_dir: Path | None = None,
    entry_class: str | None = None,
) -> list[str]:
    """
    Build commands only for explicitly permitted operations.

    The target must already have been validated by resolve_workspace_path().
    """

    if not isinstance(target, Path) or not target.is_absolute():
        raise ValueError("Target must be a resolved absolute path.")

    if operation == "python_syntax":
        if target.suffix.lower() != ".py":
            raise ValueError("Only Python files can be checked.")

        return [
            sys.executable,
            "-m",
            "py_compile",
            str(target),
        ]

    if operation == "run_python":
        if target.suffix.lower() != ".py":
            raise ValueError("Only Python files can be executed.")

        return [
            sys.executable,
            str(target),
        ]

    if operation == "compile_java":
        if target.suffix.lower() != ".java":
            raise ValueError("Only Java files can be compiled.")

        output_dir = require_build_dir(build_dir)

        return [
            require_executable("javac"),
            "-d",
            str(output_dir),
            str(target),
        ]

    if operation == "run_java":
        if target.suffix.lower() != ".java":
            raise ValueError("Only Java source files can be used as an entry point.")

        output_dir = require_build_dir(build_dir)

        if (
            not isinstance(entry_class, str)
            or not entry_class.strip()
            or not _JAVA_ENTRY_PATTERN.fullmatch(entry_class.strip())
        ):
            raise ValueError("A valid Java entry class is required.")

        return [
            require_executable("java"),
            "-cp",
            str(output_dir),
            entry_class.strip(),
        ]

    if operation == "check_javascript":
        if target.suffix.lower() not in NODE_SUFFIXES:
            raise ValueError("Only JavaScript files can be checked.")

        return [
            require_executable("node"),
            "--check",
            str(target),
        ]

    if operation == "run_node":
        if target.suffix.lower() not in NODE_SUFFIXES:
            raise ValueError("Only JavaScript files can be executed.")

        return [
            require_executable("node"),
            str(target),
        ]

    if operation == "run_typescript":
        if target.suffix.lower() != ".ts":
            raise ValueError("Only TypeScript files can be executed.")

        # Legacy helper: production execution uses TypeScript compiler
        # type-checking in the isolated TypeScript runtime.
        return [
            require_executable("node"),
            str(target),
        ]

    if operation in {"compile_c", "compile_cpp"}:
        suffix = target.suffix.lower()
        allowed = {".c"} if operation == "compile_c" else {".cpp", ".cc", ".cxx"}

        if suffix not in allowed:
            raise ValueError("Unsupported source file for this compiler.")

        output_dir = require_build_dir(build_dir)

        compiler = "gcc" if operation == "compile_c" else "g++"

        return [
            require_executable(compiler),
            str(target),
            "-o",
            str(build_output_path(output_dir)),
        ]

    if operation == "run_binary":
        if not target.is_file():
            raise ValueError("Compiled program not found.")

        if target.name not in {"program", "program.exe"}:
            raise ValueError("Only compiled program artifacts can be executed.")

        return [str(target)]

    if operation == "run_pytest":
        if not target.is_absolute():
            raise ValueError("Pytest target must be absolute.")
        if target.suffix.lower() == ".py":
            if not target.is_file():
                raise ValueError("Pytest test file not found.")
        elif not target.is_dir():
            raise ValueError("Pytest target must be a directory or Python file.")
        return [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            str(target),
        ]

    raise ValueError("Blocked: This command operation is not allowed.")
