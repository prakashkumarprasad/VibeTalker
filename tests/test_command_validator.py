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


def test_build_java_compile_and_run_commands(tmp_path):
    target = (tmp_path / "Main.java").resolve()
    build_dir = (tmp_path / "build").resolve()

    compile_command = build_allowed_command(
        "compile_java",
        target,
        build_dir
    )

    assert compile_command[1:3] == ["-d", str(build_dir)]
    assert compile_command[-1] == str(target)

    run_command = build_allowed_command(
        "run_java",
        target,
        build_dir,
        "Main"
    )

    assert "-cp" in run_command
    assert run_command[-1] == "Main"


def test_build_javascript_and_typescript_commands(tmp_path):
    js_target = (tmp_path / "app.js").resolve()
    ts_target = (tmp_path / "app.ts").resolve()

    assert build_allowed_command("check_javascript", js_target)[-2:] == [
        "--check",
        str(js_target)
    ]
    assert build_allowed_command("run_node", js_target)[-1] == str(js_target)
    assert build_allowed_command("run_typescript", ts_target)[-1] == str(ts_target)


def test_build_c_and_cpp_commands(tmp_path):
    c_target = (tmp_path / "main.c").resolve()
    cpp_target = (tmp_path / "main.cpp").resolve()
    build_dir = (tmp_path / "build").resolve()

    c_command = build_allowed_command("compile_c", c_target, build_dir)
    cpp_command = build_allowed_command("compile_cpp", cpp_target, build_dir)

    assert c_command[-2] == "-o"
    assert c_command[-1].startswith(str(build_dir))
    assert cpp_command[-2] == "-o"
    assert cpp_command[-1].startswith(str(build_dir))


def test_compile_requires_build_directory(tmp_path):
    target = (tmp_path / "Main.java").resolve()

    with pytest.raises(ValueError):
        build_allowed_command("compile_java", target)


def test_compile_rejects_wrong_suffix(tmp_path):
    target = (tmp_path / "notes.txt").resolve()
    build_dir = (tmp_path / "build").resolve()

    with pytest.raises(ValueError):
        build_allowed_command("compile_c", target, build_dir)