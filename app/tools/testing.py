
import subprocess
import sys
from pathlib import Path
from langchain.tools import tool

from ..config import WORKSPACE_ROOT


@tool
def run_pytest(test_path: str = "tests", timeout_seconds: int = 60):
    """
    Runs automated pytest tests inside the selected workspace.

    Use this tool to validate generated or modified code.

    test_path: Path to a test file or test directory.
    timeout_seconds: Maximum test execution time.
    """

    try:
        target = Path(test_path)

        if not target.is_absolute():
            target = WORKSPACE_ROOT / target

        target = target.resolve()

        try:
            target.relative_to(WORKSPACE_ROOT)
        except ValueError:
            return "PYTEST_RESULT: BLOCKED - Path outside workspace."

        if not target.exists():
            return f"PYTEST_RESULT: FAILED - Test path not found: {test_path}"

        if not (target.is_dir() or target.suffix == ".py"):
            return "PYTEST_RESULT: FAILED - Expected a test directory or Python file."

        timeout_seconds = max(1, min(timeout_seconds, 120))

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                str(target)
            ],
            cwd=WORKSPACE_ROOT,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False
        )

        output = (result.stdout or "") + (result.stderr or "")

        status = "PASSED" if result.returncode == 0 else "FAILED"

        return (
            f"PYTEST_RESULT: {status}\n"
            f"Exit code: {result.returncode}\n"
            f"Test output:\n{output[-10000:]}"
        )

    except subprocess.TimeoutExpired:
        return "PYTEST_RESULT: FAILED - Tests timed out."

    except Exception as e:
        return f"PYTEST_RESULT: FAILED - {str(e)}"
