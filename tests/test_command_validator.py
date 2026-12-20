from pathlib import Path

import pytest

from app.guardrails.command_validator import (
    build_allowed_command,
    validate_timeout,
    validate_input_text
)


def test_build_python_syntax_command(tmp_path):
    target = (tmp_path / "app.py").resolve()

    command = build_allowed_command("python_syntax", target)

    assert command[1:3] == ["-m", "py_compile"]
    assert command[-1] == str(target)


def test_build_python_execution_command(tmp_path):
    target = (tmp_path / "app.py").resolve()

    command = build_allowed_command("run_python", target)

    assert command[1] == str(target)


def test_build_pytest_command(tmp_path):
    target = tmp_path.resolve()

    command = build_allowed_command("run_pytest", target)

    assert command[1:4] == ["-m", "pytest", "-v"]
    assert command[-1] == str(target)


def test_reject_unknown_operation(tmp_path):
    with pytest.raises(ValueError):
        build_allowed_command("powershell", tmp_path.resolve())


def test_reject_non_python_file(tmp_path):
    target = (tmp_path / "script.txt").resolve()

    with pytest.raises(ValueError):
        build_allowed_command("run_python", target)


def test_valid_timeout():
    assert validate_timeout(15, 60) == 15


@pytest.mark.parametrize("timeout", [0, 61, -1, True, "15"])
def test_reject_invalid_timeout(timeout):
    with pytest.raises(ValueError):
        validate_timeout(timeout, 60)


def test_valid_program_input():
    assert validate_input_text("hello") == "hello"


def test_reject_non_string_program_input():
    with pytest.raises(ValueError):
        validate_input_text(123)


def test_reject_oversized_program_input():
    with pytest.raises(ValueError):
        validate_input_text("a" * (64 * 1024 + 1))