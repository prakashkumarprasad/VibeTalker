"""File validation tools and isolated code execution tools."""

from __future__ import annotations

import ast
import logging
import os
import re
from pathlib import Path

from langchain.tools import tool

from ..config import WORKSPACE_ROOT
from ..execution.languages import detect_java_entry, get_runtime_for_suffix
from ..execution.outputs import format_execution_output, format_failure_output
from ..execution.service import get_execution_service
from ..guardrails.command_validator import validate_input_text, validate_timeout
from ..guardrails.path_validator import resolve_workspace_path

logger = logging.getLogger(__name__)

MAX_OUTPUT_CHARS = 12000

RUNNABLE_SUFFIXES = {
    ".py",
    ".java",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".c",
    ".cpp",
    ".cc",
    ".cxx",
}


def resolve_file(file_path: str) -> Path:
    path = resolve_workspace_path(file_path, must_exist=True)

    if not path.is_file():
        raise ValueError("Expected a file.")

    if path.suffix.lower() != ".py":
        raise ValueError("Only Python files can be executed.")

    return path


def resolve_source_file(file_path: str) -> Path:
    path = resolve_workspace_path(file_path, must_exist=True)

    if not path.is_file():
        raise ValueError("Expected a file.")

    if path.suffix.lower() not in RUNNABLE_SUFFIXES:
        raise ValueError(
            "Unsupported file type. Supported: .py, .java, .js, .ts, .c, .cpp"
        )

    return path


def format_run_output(
    label: str,
    compile_status: str,
    run_status: str,
    exit_code: int,
    stdout: str = "",
    stderr: str = "",
    compile_output: str = "",
) -> str:
    return format_execution_output(
        label=label,
        compile_status=compile_status,
        run_status=run_status,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        compiler_output=compile_output,
    )


def format_failure(label: str, message: str) -> str:
    return format_failure_output(label, message)


def build_python_env(cache_dir: Path | None = None) -> dict:
    """Compatibility helper for setting a bytecode cache prefix."""

    env = os.environ.copy()

    if cache_dir is not None:
        env["PYTHONPYCACHEPREFIX"] = str(cache_dir)

    return env


@tool
def check_python_syntax(file_path: str):
    """
    Checks a Python file for syntax errors without executing it.

    Parsing is performed in-process with ``ast.parse`` and never executes the
    source file.
    """

    try:
        path = resolve_file(file_path)

        try:
            with path.open("r", encoding="utf-8", newline="") as source_file:
                source = source_file.read()
        except UnicodeDecodeError:
            return f"Syntax check failed: unsupported file encoding for {file_path}."

        try:
            ast.parse(source, filename=file_path)
        except SyntaxError as exc:
            line = exc.lineno or 1
            offset = exc.offset or 1
            message = exc.msg or "invalid syntax"
            return (
                "Syntax errors:\n"
                f"{file_path}:{line}:{offset}: SyntaxError: {message}"
            )

        return f"Syntax check passed: {file_path}"

    except Exception as exc:
        return f"Syntax check failed: {exc}"


@tool
def run_python_file(
    file_path: str,
    input_text: str = "",
    timeout_seconds: int = 15,
):
    """
    Executes a Python file inside an isolated Docker sandbox.

    For interactive programs, provide input_text.
    Do not use shell commands or Python -c.
    """

    label = file_path

    try:
        path = resolve_file(file_path)
        label = path.relative_to(WORKSPACE_ROOT).as_posix()

        timeout_seconds = validate_timeout(timeout_seconds, maximum=60)
        input_text = validate_input_text(input_text)

        outcome = get_execution_service().execute_source(
            WORKSPACE_ROOT,
            label,
            timeout_seconds,
            input_text,
            run_only=True,
        )
        return outcome.render()

    except ValueError as exc:
        return format_failure(label, f"Execution blocked: {exc}")

    except Exception as exc:
        logger.exception("run_python_file failed")
        return format_failure(label, f"Execution failed: {exc}")


@tool
def compile_and_run(
    file_path: str,
    input_text: str = "",
    timeout_seconds: int = 30,
):
    """
    Compiles (when required) and runs a source file in an isolated sandbox.

    Supports Python (.py), Java (.java), JavaScript (.js/.mjs/.cjs),
    TypeScript (.ts with real tsc type checking), C (.c) and
    C++ (.cpp/.cc/.cxx).
    For interactive programs, provide input_text.
    """

    label = file_path

    try:
        path = resolve_source_file(file_path)
        label = path.relative_to(WORKSPACE_ROOT).as_posix()

        # Validate suffix early through the extensible runtime registry.
        get_runtime_for_suffix(path.suffix.lower())

        timeout_seconds = validate_timeout(timeout_seconds, maximum=60)
        input_text = validate_input_text(input_text)

        outcome = get_execution_service().execute_source(
            WORKSPACE_ROOT,
            label,
            timeout_seconds,
            input_text,
            run_only=False,
        )
        return outcome.render()

    except ValueError as exc:
        return format_failure(label, f"Execution blocked: {exc}")

    except Exception as exc:
        logger.exception("compile_and_run failed")
        return format_failure(label, f"Execution failed: {exc}")
