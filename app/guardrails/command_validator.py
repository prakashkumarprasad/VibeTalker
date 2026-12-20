import sys
from pathlib import Path

MAX_STDIN_BYTES = 64 * 1024


def validate_timeout(timeout_seconds: int, maximum: int) -> int:
    """Validate execution timeout."""

    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int):
        raise ValueError("Timeout must be an integer.")

    if not 1 <= timeout_seconds <= maximum:
        raise ValueError(f"Timeout must be between 1 and {maximum} seconds.")

    return timeout_seconds


def validate_input_text(input_text: str) -> str:
    """Validate input passed to a Python program."""

    if not isinstance(input_text, str):
        raise ValueError("Program input must be a string.")

    if len(input_text.encode("utf-8")) > MAX_STDIN_BYTES:
        raise ValueError("Program input exceeds the 64 KB limit.")

    return input_text


def build_allowed_command(operation: str, target: Path) -> list[str]:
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

    if operation == "run_pytest":
        return [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            str(target)
        ]

    raise ValueError("Blocked: This command operation is not allowed.")