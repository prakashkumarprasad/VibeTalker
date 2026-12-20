import subprocess
from pathlib import Path

from langchain.tools import tool

from ..config import WORKSPACE_ROOT
from ..guardrails.path_validator import resolve_workspace_path
from ..guardrails.command_validator import (
    build_allowed_command,
    validate_timeout,
    validate_input_text
)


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

        result = subprocess.run(
            command,
            cwd=WORKSPACE_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            shell=False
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