import subprocess
from pathlib import Path
from langchain.tools import tool

from ..config import WORKSPACE_ROOT

ALLOWED_COMMANDS = {
    "python",
    "py",
    "pytest",
    "git",
    "javac",
    "java",
    "node"
}

@tool
def run_command(
    executable: str,
    arguments: list[str] = [],
    timeout_seconds: int = 30
):
    """
    Executes an allowed terminal program inside the workspace.

    Use this to run Python scripts, Java programs, tests,
    Git inspection commands and other supported operations.

    executable: Program to execute, such as python or pytest.
    arguments: List of command-line arguments.
    timeout_seconds: Maximum execution time.
    """

    try:
        executable_name = Path(executable).name.lower()

        if executable_name not in ALLOWED_COMMANDS:
            return "Error: This executable is not allowed."

        # Restrict Git to read-only inspection for now.
        if executable_name == "git":
            if not arguments or arguments[0] not in {
                "status", "diff", "log", "show", "branch"
            }:
                return "Blocked: This Git operation requires approval."

        # Do not allow inline Python code execution for now.
        if executable_name in {"python", "py"}:
            if "-c" in arguments:
                return "Blocked: Inline Python execution is not allowed."

        timeout_seconds = max(1, min(timeout_seconds, 60))

        result = subprocess.run(
            [executable, *arguments],
            cwd=WORKSPACE_ROOT,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False
        )

        output = (result.stdout or "") + (result.stderr or "")

        return (
            f"Exit code: {result.returncode}\n"
            f"Output:\n{output[:12000]}"
        )

    except subprocess.TimeoutExpired:
        return "Error: Command execution timed out."

    except Exception as e:
        return f"Error executing command: {str(e)}"