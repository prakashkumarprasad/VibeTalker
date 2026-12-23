import shutil

import pytest

from app.guardrails import path_validator
from app.tools import terminal


@pytest.fixture
def isolated_workspace(tmp_path, monkeypatch):
    workspace = tmp_path.resolve()

    monkeypatch.setattr(path_validator, "WORKSPACE_ROOT", workspace)
    monkeypatch.setattr(terminal, "WORKSPACE_ROOT", workspace)

    return workspace


def test_python_compile_and_run_success(isolated_workspace):
    (isolated_workspace / "hello.py").write_text(
        "print('hello from python')",
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "hello.py"
    })

    assert "COMPILE_RESULT: PASSED" in result
    assert "RUN_RESULT: PASSED" in result
    assert "hello from python" in result


def test_python_compile_and_run_syntax_error(isolated_workspace):
    (isolated_workspace / "broken.py").write_text(
        "def broken(:\n    pass",
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "broken.py"
    })

    assert "COMPILE_RESULT: FAILED" in result
    assert "RUN_RESULT: NOT_RUN" in result


def test_python_compile_and_run_runtime_error(isolated_workspace):
    (isolated_workspace / "crash.py").write_text(
        "print(1 / 0)",
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "crash.py"
    })

    assert "COMPILE_RESULT: PASSED" in result
    assert "RUN_RESULT: FAILED" in result
    assert "ZeroDivisionError" in result


@pytest.mark.skipif(shutil.which("javac") is None, reason="Java not installed")
def test_java_compile_and_run(isolated_workspace):
    (isolated_workspace / "Main.java").write_text(
        'public class Main { public static void main(String[] a) '
        '{ System.out.println("hello java"); } }',
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "Main.java"
    })

    assert "COMPILE_RESULT: PASSED" in result
    assert "RUN_RESULT: PASSED" in result
    assert "hello java" in result


@pytest.mark.skipif(shutil.which("node") is None, reason="Node not installed")
def test_javascript_compile_and_run(isolated_workspace):
    (isolated_workspace / "app.js").write_text(
        "console.log('hello ' + 'js');",
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "app.js"
    })

    assert "COMPILE_RESULT: PASSED" in result
    assert "RUN_RESULT: PASSED" in result
    assert "hello js" in result


@pytest.mark.skipif(shutil.which("node") is None, reason="Node not installed")
def test_typescript_compile_and_run(isolated_workspace):
    (isolated_workspace / "app.ts").write_text(
        'const message: string = "hello ts";\nconsole.log(message);',
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "app.ts"
    })

    assert "COMPILE_RESULT: PASSED" in result
    assert "RUN_RESULT: PASSED" in result
    assert "hello ts" in result


@pytest.mark.skipif(shutil.which("node") is None, reason="Node not installed")
def test_typescript_type_error_fails_compile(isolated_workspace):
    (isolated_workspace / "bad.ts").write_text(
        'const count: number = "not a number";\nconsole.log(count);',
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "bad.ts"
    })

    assert "COMPILE_RESULT: FAILED" in result
    assert "RUN_RESULT: NOT_RUN" in result
    assert "TS2322" in result or "not assignable" in result


@pytest.mark.skipif(shutil.which("gcc") is None, reason="GCC not installed")
def test_c_compile_and_run(isolated_workspace):
    (isolated_workspace / "main.c").write_text(
        '#include <stdio.h>\n'
        'int main(void) { printf("hello c"); return 0; }',
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "main.c"
    })

    assert "COMPILE_RESULT: PASSED" in result
    assert "RUN_RESULT: PASSED" in result
    assert "hello c" in result


def test_compile_and_run_rejects_unsupported_file(isolated_workspace):
    (isolated_workspace / "notes.txt").write_text(
        "hello",
        encoding="utf-8"
    )

    result = terminal.compile_and_run.invoke({
        "file_path": "notes.txt"
    })

    assert "COMPILE_RESULT: FAILED" in result
    assert "Unsupported file type" in result
