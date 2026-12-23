import re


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
)

JAVAC_PATTERN = re.compile(
    r"(?m)^(?P<file>[^\r\n:]+\.java):(?P<line>\d+):\s*error:\s*(?P<message>[^\r\n]+)"
)

GCC_PATTERN = re.compile(
    r"(?m)^(?P<file>[^\r\n:]+):(?P<line>\d+):(?:\d+:)?\s*"
    r"(?:fatal )?error:\s*(?P<message>[^\r\n]+)"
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

    return any(marker in content for marker in FAILURE_MARKERS)


def is_repairable_failure(content: str) -> bool:
    """
    Return True only for real source-code compile/runtime failures.
    Blocked operations and missing compilers are not code bugs.
    """

    if not isinstance(content, str):
        return False

    if not is_execution_failure(content):
        return False

    if any(marker in content for marker in NON_REPAIRABLE_MARKERS):
        return False

    return (
        "COMPILE_RESULT: FAILED" in content
        or "RUN_RESULT: FAILED" in content
    )


def _extract_error_sections(output: str) -> str:
    """Keep only the Errors / Compiler output sections, not program stdout."""

    collected = []
    collecting = False

    for line in output.splitlines():
        stripped = line.strip()

        if stripped in {"Errors:", "Compiler output:"}:
            collecting = True
            continue

        if (
            stripped == "Output:"
            or stripped.startswith(
                (
                    "File:",
                    "COMPILE_RESULT:",
                    "RUN_RESULT:",
                    "Exit code:",
                )
            )
        ):
            collecting = False
            continue

        if collecting:
            collected.append(line)

    return "\n".join(collected)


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

    original = output if isinstance(output, str) else ""

    # Ignore program stdout when dedicated error sections exist.
    error_text = _extract_error_sections(original)

    text = error_text if error_text.strip() else original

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
