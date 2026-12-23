
import logging
import subprocess

from langchain.tools import tool

from ..config import WORKSPACE_ROOT
from ..guardrails.path_validator import resolve_workspace_path
from ..guardrails.command_validator import (
    build_allowed_command,
    validate_timeout
)


@tool
def run_pytest(test_path: str = "tests", timeout_seconds: int = 60):
    """
    Runs automated pytest tests inside the selected workspace.

    Use this tool to validate generated or modified code.

    test_path: Path to a test file or test directory.
    timeout_seconds: Maximum test execution time.
    """

    try:
        # Validate timeout
        if not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool):
            return "PYTEST_RESULT: FAILED - Invalid timeout value."

        timeout_seconds = validate_timeout(
            timeout_seconds,
            maximum=120
)

        # Validate path using centralized guardrails
        target = resolve_workspace_path(
            test_path,
            must_exist=True
        )

        if not (
            target.is_dir()
            or (target.is_file() and target.suffix.lower() == ".py")
        ):
            return "PYTEST_RESULT: BLOCKED - Expected a test directory or Python file."

        logging.getLogger(__name__).info(
            "Running pytest on: %s",
            target
        )

        result = subprocess.run(
          build_allowed_command("run_pytest", target),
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

    except FileNotFoundError:
        return f"PYTEST_RESULT: FAILED - Test path not found: {test_path}"

    except ValueError as e:
        return f"PYTEST_RESULT: BLOCKED - {str(e)}"

    except subprocess.TimeoutExpired:
        return "PYTEST_RESULT: FAILED - Tests timed out."

    except Exception as e:
        return f"PYTEST_RESULT: FAILED - {str(e)}"
