import shutil
import sys
from pathlib import Path

MAX_STDIN_BYTES = 64 * 1024

NODE_SUFFIXES = {".js", ".mjs", ".cjs"}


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

    return build_dir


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
            str(target)
        ]

    if operation == "run_python":
        if target.suffix.lower() != ".py":
            raise ValueError("Only Python files can be executed.")

        return [
            sys.executable,
            str(target)
        ]

    if operation == "compile_java":
        if target.suffix.lower() != ".java":
            raise ValueError("Only Java files can be compiled.")

        output_dir = require_build_dir(build_dir)

        return [
            require_executable("javac"),
            "-d",
            str(output_dir),
            str(target)
        ]

    if operation == "run_java":
        output_dir = require_build_dir(build_dir)

        if not isinstance(entry_class, str) or not entry_class.strip():
            raise ValueError("A Java entry class is required.")

        return [
            require_executable("java"),
            "-cp",
            str(output_dir),
            entry_class
        ]

    if operation == "check_javascript":
        if target.suffix.lower() not in NODE_SUFFIXES:
            raise ValueError("Only JavaScript files can be checked.")

        return [
            require_executable("node"),
            "--check",
            str(target)
        ]

    if operation == "run_node":
        if target.suffix.lower() not in NODE_SUFFIXES:
            raise ValueError("Only JavaScript files can be executed.")

        return [
            require_executable("node"),
            str(target)
        ]

    if operation == "run_typescript":
        if target.suffix.lower() != ".ts":
            raise ValueError("Only TypeScript files can be executed.")

        return [
            require_executable("node"),
            str(target)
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
            str(build_output_path(output_dir))
        ]

    if operation == "run_binary":
        if not target.is_file():
            raise ValueError("Compiled program not found.")

        return [str(target)]

    if operation == "run_pytest":
        return [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            str(target)
        ]

    raise ValueError("Blocked: This command operation is not allowed.")
