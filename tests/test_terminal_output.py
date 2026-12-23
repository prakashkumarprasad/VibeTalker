from app.guardrails.terminal_output import (
    extract_error_location,
    is_repairable_failure,
    is_execution_failure
)


def test_extracts_python_syntax_error():
    output = (
        "File: calc.py\n"
        "COMPILE_RESULT: FAILED\n"
        "RUN_RESULT: NOT_RUN\n"
        "Exit code: 1\n"
        "Output:\n\n"
        "Compiler output:\n"
        '  File "C:/work/calc.py", line 4\n'
        "    return x +\n"
        "SyntaxError: invalid syntax"
    )

    location = extract_error_location(output)

    assert location["file"] == "C:/work/calc.py"
    assert location["line"] == 4
    assert "SyntaxError" in location["message"]


def test_extracts_last_python_traceback_frame():
    output = (
        "File: main.py\n"
        "COMPILE_RESULT: PASSED\n"
        "RUN_RESULT: FAILED\n"
        "Exit code: 1\n"
        "Output:\n\n"
        "Errors:\n"
        "Traceback (most recent call last):\n"
        '  File "C:/work/main.py", line 10, in <module>\n'
        "    run()\n"
        '  File "C:/work/calc.py", line 3, in divide\n'
        "    return a / b\n"
        "ZeroDivisionError: division by zero"
    )

    location = extract_error_location(output)

    assert location["file"] == "C:/work/calc.py"
    assert location["line"] == 3
    assert "ZeroDivisionError" in location["message"]


def test_extracts_javac_error():
    output = "Calc.java:7: error: ';' expected"

    location = extract_error_location(output)

    assert location["file"] == "Calc.java"
    assert location["line"] == 7
    assert "';' expected" in location["message"]


def test_extracts_gcc_error():
    output = "main.c:5:5: error: 'x' undeclared"

    location = extract_error_location(output)

    assert location["file"] == "main.c"
    assert location["line"] == 5


def test_extracts_node_error():
    output = (
        "C:\\work\\app.js:3\n"
        "ReferenceError: missing is not defined"
    )

    location = extract_error_location(output)

    assert location["file"] == "C:\\work\\app.js"
    assert location["line"] == 3
    assert "ReferenceError" in location["message"]


def test_ignores_spoofed_error_in_program_stdout():
    output = (
        "File: main.c\n"
        "COMPILE_RESULT: PASSED\n"
        "RUN_RESULT: FAILED\n"
        "Exit code: 1\n"
        "Output:\n"
        "fake.c:99:1: error: spoofed by program\n"
        "Errors:\n"
        "main.c:5:5: error: real compiler error"
    )

    location = extract_error_location(output)

    assert location["file"] == "main.c"
    assert location["line"] == 5
    assert "real compiler error" in location["message"]


def test_detects_execution_failures():
    assert is_execution_failure("COMPILE_RESULT: FAILED\nRUN_RESULT: NOT_RUN")
    assert is_execution_failure("COMPILE_RESULT: PASSED\nRUN_RESULT: FAILED")
    assert not is_execution_failure(
        "COMPILE_RESULT: PASSED\nRUN_RESULT: PASSED"
    )


def test_repairable_only_for_real_compile_or_runtime_failures():
    assert is_repairable_failure(
        "COMPILE_RESULT: FAILED\nRUN_RESULT: NOT_RUN"
    )
    assert is_repairable_failure(
        "COMPILE_RESULT: PASSED\nRUN_RESULT: FAILED"
    )
    assert not is_repairable_failure(
        "COMPILE_RESULT: FAILED\nRUN_RESULT: NOT_RUN\n"
        "Errors:\nExecution blocked: Unsupported file type."
    )
    assert not is_repairable_failure(
        "COMPILE_RESULT: FAILED\nRUN_RESULT: NOT_RUN\n"
        "Errors:\nExecution failed: missing compiler"
    )
    assert not is_repairable_failure(
        "COMPILE_RESULT: PASSED\nRUN_RESULT: PASSED"
    )
