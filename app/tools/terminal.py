import os
import re
import subprocess
import tempfile
from pathlib import Path

from langchain.tools import tool

from ..config import WORKSPACE_ROOT
from ..guardrails.path_validator import resolve_workspace_path
from ..guardrails.command_validator import (
    build_allowed_command,
    build_output_path,
    validate_timeout,
    validate_input_text
)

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
    ".cxx"
}


def resolve_file(file_path: str):
    path = resolve_workspace_path(
        file_path,
        must_exist=True
    )

    if not path.is_file():
        raise ValueError("Expected a file.")

    if path.suffix.lower() != ".py":
        raise ValueError("Only Python files can be executed.")

    return path


def resolve_source_file(file_path: str):
    path = resolve_workspace_path(
        file_path,
        must_exist=True
    )

    if not path.is_file():
        raise ValueError("Expected a file.")

    if path.suffix.lower() not in RUNNABLE_SUFFIXES:
        raise ValueError(
            "Unsupported file type. Supported: .py, .java, .js, .ts, .c, .cpp"
        )

    return path


def detect_java_entry(path: Path) -> str:
    """Return the Java fully qualified class name for a source file."""

    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return path.stem

    match = re.search(r"(?m)^\s*package\s+([\w.]+)\s*;", source)

    if match:
        return f"{match.group(1)}.{path.stem}"

    return path.stem


def format_run_output(
    label: str,
    compile_status: str,
    run_status: str,
    exit_code: int,
    stdout: str = "",
    stderr: str = "",
    compile_output: str = ""
) -> str:
    parts = [
        f"File: {label}",
        f"COMPILE_RESULT: {compile_status}",
        f"RUN_RESULT: {run_status}",
        f"Exit code: {exit_code}",
        f"Output:\n{stdout[:MAX_OUTPUT_CHARS]}",
    ]

    if stderr.strip():
        parts.append(f"Errors:\n{stderr[:MAX_OUTPUT_CHARS]}")

    if compile_output.strip():
        parts.append(
            f"Compiler output:\n{compile_output[:MAX_OUTPUT_CHARS]}"
        )

    return "\n".join(parts)


def format_failure(label: str, message: str) -> str:
    return format_run_output(
        label,
        "FAILED",
        "NOT_RUN",
        1,
        stderr=message
    )


def build_python_env(cache_dir: Path | None = None) -> dict:
    """Avoid writing __pycache__ files into the workspace."""

    env = os.environ.copy()

    if cache_dir is not None:
        env["PYTHONPYCACHEPREFIX"] = str(cache_dir)

    return env


@tool
def check_python_syntax(file_path: str):
    """
    Checks a Python file for syntax errors without executing it.
    """

    try:
        path = resolve_file(file_path)

        command = build_allowed_command(
            "python_syntax",
            path
        )

        with tempfile.TemporaryDirectory(
            prefix="vibetalker_pycache_"
        ) as cache_dir:
            result = subprocess.run(
                command,
                cwd=WORKSPACE_ROOT,
                capture_output=True,
                text=True,
                timeout=15,
                shell=False,
                env=build_python_env(Path(cache_dir).resolve())
            )

        if result.returncode == 0:
            return f"Syntax check passed: {file_path}"

        return f"Syntax errors:\n{result.stderr}"

    except Exception as e:
        return f"Syntax check failed: {str(e)}"


@tool
def run_python_file(
    file_path: str,
    input_text: str = "",
    timeout_seconds: int = 15
):
    """
    Executes a Python file inside the workspace.

    For interactive programs, provide input_text.
    Do not use shell commands or Python -c.
    """

    try:
        path = resolve_file(file_path)

        timeout_seconds = validate_timeout(
            timeout_seconds,
            maximum=60
        )

        input_text = validate_input_text(input_text)

        command = build_allowed_command(
            "run_python",
            path
        )

        result = subprocess.run(
            command,
            cwd=path.parent,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False
        )

        output = result.stdout or ""

        if result.stderr:
            output += "\nErrors:\n" + result.stderr

        return (
            f"Exit code: {result.returncode}\n"
            f"Output:\n{output[:12000]}"
        )

    except subprocess.TimeoutExpired:
        return "Error: Program execution timed out."

    except ValueError as e:
        return f"Execution blocked: {str(e)}"

    except Exception as e:
        return f"Execution failed: {str(e)}"


@tool
def compile_and_run(
    file_path: str,
    input_text: str = "",
    timeout_seconds: int = 30
):
    """
    Compiles (when required) and runs a source file inside the workspace.

    Supports Python (.py), Java (.java), JavaScript (.js/.mjs/.cjs),
    TypeScript (.ts), C (.c) and C++ (.cpp/.cc/.cxx).
    For interactive programs, provide input_text.
    """

    label = file_path

    try:
        path = resolve_source_file(file_path)

        label = str(path.relative_to(WORKSPACE_ROOT))

        timeout_seconds = validate_timeout(
            timeout_seconds,
            maximum=60
        )

        input_text = validate_input_text(input_text)

        suffix = path.suffix.lower()

        with tempfile.TemporaryDirectory(
            prefix="vibetalker_build_"
        ) as temp_dir:

            build_dir = Path(temp_dir).resolve()

            compile_step = None

            if suffix == ".py":
                compile_step = build_allowed_command(
                    "python_syntax",
                    path
                )
            elif suffix == ".java":
                compile_step = build_allowed_command(
                    "compile_java",
                    path,
                    build_dir
                )
            elif suffix in {".js", ".mjs", ".cjs"}:
                compile_step = build_allowed_command(
                    "check_javascript",
                    path
                )
            elif suffix in {".c", ".cpp", ".cc", ".cxx"}:
                operation = "compile_c" if suffix == ".c" else "compile_cpp"

                compile_step = build_allowed_command(
                    operation,
                    path,
                    build_dir
                )

            compile_status = "SKIPPED"
            compile_output = ""

            if compile_step is not None:

                try:
                    compiled = subprocess.run(
                        compile_step,
                        cwd=WORKSPACE_ROOT,
                        capture_output=True,
                        text=True,
                        timeout=60,
                        shell=False,
                        env=build_python_env(build_dir)
                    )
                except subprocess.TimeoutExpired:
                    return format_run_output(
                        label,
                        "FAILED",
                        "NOT_RUN",
                        1,
                        stderr="Compilation timed out."
                    )

                compile_output = (
                    (compiled.stdout or "") + (compiled.stderr or "")
                )

                if compiled.returncode != 0:
                    return format_run_output(
                        label,
                        "FAILED",
                        "NOT_RUN",
                        compiled.returncode,
                        compile_output=compile_output
                    )

                compile_status = "PASSED"

            if suffix == ".py":
                run_step = build_allowed_command("run_python", path)
            elif suffix == ".java":
                run_step = build_allowed_command(
                    "run_java",
                    path,
                    build_dir,
                    detect_java_entry(path)
                )
            elif suffix in {".js", ".mjs", ".cjs"}:
                run_step = build_allowed_command("run_node", path)
            elif suffix == ".ts":
                run_step = build_allowed_command("run_typescript", path)
            else:
                run_step = build_allowed_command(
                    "run_binary",
                    build_output_path(build_dir)
                )

            try:
                result = subprocess.run(
                    run_step,
                    cwd=path.parent,
                    input=input_text,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    shell=False,
                    env=build_python_env(build_dir)
                )
            except subprocess.TimeoutExpired:
                return format_run_output(
                    label,
                    compile_status,
                    "FAILED",
                    1,
                    stderr="Program execution timed out."
                )

            run_status = "PASSED" if result.returncode == 0 else "FAILED"

            return format_run_output(
                label,
                compile_status,
                run_status,
                result.returncode,
                stdout=result.stdout or "",
                stderr=result.stderr or "",
                compile_output=compile_output
            )

    except ValueError as e:
        return format_failure(label, f"Execution blocked: {str(e)}")

    except Exception as e:
        return format_failure(label, f"Execution failed: {str(e)}")
