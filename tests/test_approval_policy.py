import pytest

from app.guardrails.approval import (
    requires_human_approval
)


@pytest.mark.parametrize(
    "tool_name",
    [
        "apply_patch",
        "run_python_file",
        "compile_and_run",
        "run_pytest"
    ]
)
def test_sensitive_tools_require_approval(tool_name):
    assert requires_human_approval(tool_name) is True


@pytest.mark.parametrize(
    "tool_name",
    [
        "list_files",
        "read_file",
        "search_code",
        "write_file",
        "check_python_syntax"
    ]
)
def test_safe_tools_do_not_require_approval(tool_name):
    assert requires_human_approval(tool_name) is False