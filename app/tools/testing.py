"""Isolated automated pytest execution tool."""

from __future__ import annotations

import logging

from langchain.tools import tool

from ..config import WORKSPACE_ROOT
from ..execution.outputs import format_pytest_output
from ..execution.service import get_execution_service
from ..guardrails.command_validator import validate_timeout
from ..guardrails.path_validator import resolve_workspace_path


def _pytest_error(status: str, message: str) -> str:
    return format_pytest_output(
        status=status,
        exit_code=1,
        output=message,
    )


@tool
def run_pytest(test_path: str = "tests", timeout_seconds: int = 60):
    """
    Runs automated pytest tests inside the isolated execution sandbox.

    Use this tool to validate generated or modified code.
    test_path: Path to a test file or test directory inside the workspace.
    timeout_seconds: Maximum test execution time.
    """

    try:
        timeout_seconds = validate_timeout(timeout_seconds, maximum=120)

        target = resolve_workspace_path(test_path, must_exist=True)

        if not (
            target.is_dir()
            or (target.is_file() and target.suffix.lower() == ".py")
        ):
            return _pytest_error(
                "BLOCKED", "Expected a test directory or Python file."
            )

        relative = target.relative_to(WORKSPACE_ROOT).as_posix()

        logging.getLogger(__name__).info(
            "Running isolated pytest on: %s", relative
        )

        return get_execution_service().run_pytest(
            WORKSPACE_ROOT,
            relative,
            timeout_seconds,
        )

    except FileNotFoundError:
        return _pytest_error(
            "FAILED", f"Test path not found: {test_path}"
        )

    except ValueError as exc:
        return _pytest_error("BLOCKED", str(exc))

    except Exception as exc:
        logging.getLogger(__name__).exception("run_pytest failed")
        return _pytest_error("FAILED", f"{type(exc).__name__}: {exc}")
