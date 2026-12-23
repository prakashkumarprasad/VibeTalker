"""Failure detection and error location extraction for tool output.

Parsing relies on the nonce-protected sections produced by the execution
service so program stdout cannot spoof error locations or pass/fail markers.
"""

from __future__ import annotations

import re

from ..execution.outputs import parse_execution_output

FAILURE_MARKERS = (
    "COMPILE_RESULT: FAILED",
    "RUN_RESULT: FAILED",
    "Execution blocked:",
    "Execution failed:",
)

NON_REPAIRABLE_MARKERS = (
    "Execution blocked:",
    "Execution failed:",
    "Unsupported file type",
    "not installed",
    "not available in the executor image",
    "could not produce a safe patch",
)

JAVAC_PATTERN = re.compile(
    r"(?m)^(?P<file>[^\r\n:]+\.java):(?P<line>\d+):\s*error:\s*(?P<message>[^\r\n]+)"
)

GCC_PATTERN = re.compile(
    r"(?m)^(?P<file>[^\r\n:]+):(?P<line>\d+):(?:\d+:)?\s*"
    r"(?:fatal )?error:\s*(?P<message>[^\r\n]+)"
)

TYPESCRIPT_PATTERNS = (
    re.compile(
        r"(?m)^(?P<file>[^\r\n(]+\.(?:ts|tsx))\((?P<line>\d+),(?P<column>\d+)\):\s*error\s+(?P<code>TS\d+):\s*(?P<message>[^\r\n]+)"
    ),
    re.compile(
        r"(?m)^(?P<file>[^\r\n:]+\.(?:ts|tsx)):(?P<line>\d+):(?P<column>\d+)\s*-\s*error\s+(?P<code>TS\d+):\s*(?P<message>[^\r\n]+)"
    ),
)

PYTHON_FRAME_PATTERN = re.compile(
    r'File "(?P<file>[^"]+)", line (?P<line>\d+)'
)

NODE_PATTERN = re.compile(
    r"(?m)^(?P<file>(?:[A-Za-z]:)?[^\r\n:]*\.(?:js|mjs|cjs|ts)):"
    r"(?P<line>\d+)(?::(?P<column>\d+))?"
)

GENERIC_LOCATION_PATTERN = re.compile(
    r"(?m)^(?P<file>(?:[A-Za-z]:)?[^\r\n:]*\.(?:py|java|js|mjs|cjs|ts|c|cc|cpp|cxx)):"
    r"(?P<line>\d+)"
)

EXCEPTION_LINE_PATTERN = re.compile(
    r"(?m)^(?P<name>[A-Za-z_][\w.]*(?:Error|Exception|Warning)):\s*(?P<message>.*)$"
)


def is_execution_failure(content: str) -> bool:
    """Return True when compile_and_run output reports a failure."""

    if not isinstance(content, str):
        return False

    parsed = parse_execution_output(content)
    if parsed.compile_status in {"FAILED"} or parsed.run_status in {"FAILED"}:
        return True
    if parsed.timed_out or parsed.backend_error:
        return True

    if not parsed.compile_status and not parsed.run_status:
        return content.strip().startswith(
            ("Execution blocked:", "Execution failed:")
        )
    return False


def is_repairable_failure(content: str) -> bool:
    """
    Return True only for real source-code compile/runtime failures.
    Blocked operations, resource-limits, timeouts and missing compilers
    are not source-code bugs and must not enter the Fixer loop.
    """

    if not isinstance(content, str):
        return False

    parsed = parse_execution_output(content)
    if parsed.timed_out or parsed.backend_error:
        return False

    failed = (
        parsed.compile_status == "FAILED" or parsed.run_status == "FAILED"
    )
    if not failed:
        return False

    diagnostic_text = "\n".join(
        part
        for part in (parsed.compiler_output, parsed.stderr)
        if part
    )

    if any(marker in diagnostic_text for marker in NON_REPAIRABLE_MARKERS):
        return False

    return True


def _extract_error_sections(output: str) -> str:
    """Keep only trusted error/compiler sections, never program stdout."""

    parsed = parse_execution_output(output)
    parts = []
    if parsed.compiler_output.strip():
        parts.append(parsed.compiler_output)
    if parsed.stderr.strip():
        parts.append(parsed.stderr)
    return "\n".join(parts)


def _last_exception_message(text: str) -> str:
    matches = list(EXCEPTION_LINE_PATTERN.finditer(text))

    if not matches:
        return ""

    match = matches[-1]

    return f"{match.group('name')}: {match.group('message')}".strip()


def extract_error_location(output: str) -> dict:
    """
    Best-effort extraction of the failing file, line and message
    from compiler, interpreter or runtime output.
    """

    parsed = parse_execution_output(
        output if isinstance(output, str) else ""
    )
    error_text = _extract_error_sections(output if isinstance(output, str) else "")

    # Prefer dedicated error/compiler sections when available; otherwise fall
    # back to raw text only for manually supplied diagnostic snippets (not
    # when a formatted result with an untrusted Output section is present).
    if error_text.strip():
        text = error_text
    elif any(
        line.strip() in {"Compiler output:", "Errors:", "Output:", "Test output:"}
        for line in (output if isinstance(output, str) else "").splitlines()
    ):
        text = ""
    else:
        text = output if isinstance(output, str) else ""

    for pattern in TYPESCRIPT_PATTERNS:
        match = pattern.search(text)
        if match:
            return {
                "file": match.group("file").strip(),
                "line": int(match.group("line")),
                "message": (
                    f"{match.group('code')}: {match.group('message')}".strip()
                ),
            }

    for pattern in (JAVAC_PATTERN, GCC_PATTERN):
        match = pattern.search(text)

        if match:
            return {
                "file": match.group("file").strip(),
                "line": int(match.group("line")),
                "message": match.group("message").strip(),
            }

    python_frames = list(PYTHON_FRAME_PATTERN.finditer(text))

    if python_frames:
        match = python_frames[-1]

        return {
            "file": match.group("file").strip(),
            "line": int(match.group("line")),
            "message": _last_exception_message(text),
        }

    node_match = NODE_PATTERN.search(text)

    if node_match:
        return {
            "file": node_match.group("file").strip(),
            "line": int(node_match.group("line")),
            "message": _last_exception_message(text),
        }

    generic_match = GENERIC_LOCATION_PATTERN.search(text)

    if generic_match:
        return {
            "file": generic_match.group("file").strip(),
            "line": int(generic_match.group("line")),
            "message": _last_exception_message(text),
        }

    return {
        "file": None,
        "line": None,
        "message": text.strip().splitlines()[-1] if text.strip() else "",
    }
