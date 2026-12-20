
import subprocess
import sys
from pathlib import Path
from langchain.tools import tool

from ..config import WORKSPACE_ROOT


def resolve_file(file_path: str):
    """Resolve a Python file inside the workspace."""

    path = (WORKSPACE_ROOT / file_path).resolve()

    try:
        path.relative_to(WORKSPACE_ROOT)
    except ValueError:
        raise ValueError("File is outside the workspace.")

    if not path.is_file():
        raise FileNotFoundError("Python file does not exist.")

    if path.suffix.lower() != ".py":
        raise ValueError("Only Python files can be executed.")

    return path


@tool
def check_python_syntax(file_path: str):
    """
    Checks a Python file for syntax errors without executing it.

    Use this after creating or modifying a Python file.
    """

    try:
        path = resolve_file(file_path)

        result = subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)],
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

    Use this when the user requests execution or when testing is
    necessary and safe.

    For interactive programs, provide input_text.
    Example input_text: "2 + 3\\nexit\\n"

    Do not use bash, shell commands, heredocs or Python -c.
    """

    try:
        path = resolve_file(file_path)

        if not 1 <= timeout_seconds <= 60:
            return "Error: Timeout must be between 1 and 60 seconds."

        result = subprocess.run(
            [sys.executable, str(path)],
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

    except Exception as e:
        return f"Execution failed: {str(e)}"
