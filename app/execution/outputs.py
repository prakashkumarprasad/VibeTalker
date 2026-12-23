"""Trusted execution output formatting and parsing helpers.

Tool output is rendered with a per-result random nonce around sections produced
by the sandboxed process. Program stdout cannot forge section headers because
the nonce is added after the process exits and is never exposed to the
container. A legacy parser remains available for old checkpoints and tests.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

_MARKER = r"<<<VIBETALKER:([0-9a-f]{16}):(COMPILER|ERRORS|OUTPUT|PYTEST):(BEGIN|END)>>>"
_MARKER_RE = re.compile(_MARKER)


@dataclass
class ParsedExecution:
    label: str = ""
    compile_status: str = ""
    run_status: str = ""
    exit_code: int | None = None
    compiler_output: str = ""
    stderr: str = ""
    stdout: str = ""
    timed_out: bool = False
    backend_error: bool = False
    marked: bool = False


def format_execution_output(
    *,
    label: str,
    compile_status: str,
    run_status: str,
    exit_code: int,
    stdout: str = "",
    stderr: str = "",
    compiler_output: str = "",
    timed_out: bool = False,
    backend_error: bool = False,
    duration_ms: int | None = None,
) -> str:
    """Render execution output with nonce-protected sections."""

    token = secrets.token_hex(8)
    parts = [
        f"File: {label}",
        f"COMPILE_RESULT: {compile_status}",
        f"RUN_RESULT: {run_status}",
        f"Exit code: {exit_code}",
    ]

    if timed_out:
        parts.append("TIMED_OUT: true")
    if backend_error:
        parts.append("BACKEND_ERROR: true")
    if duration_ms is not None:
        parts.append(f"Duration: {duration_ms} ms")

    def section(name: str, title: str, content: str) -> None:
        parts.append(f"{title}:")
        parts.append(f"<<<VIBETALKER:{token}:{name}:BEGIN>>>")
        parts.append(content)
        parts.append(f"<<<VIBETALKER:{token}:{name}:END>>>")

    if compiler_output.strip():
        section("COMPILER", "Compiler output", compiler_output)
    if stderr.strip():
        section("ERRORS", "Errors", stderr)
    section("OUTPUT", "Output", stdout)

    return "\n".join(parts)


def format_failure_output(label: str, message: str) -> str:
    return format_execution_output(
        label=label,
        compile_status="FAILED",
        run_status="NOT_RUN",
        exit_code=1,
        stderr=message,
        backend_error=True,
    )


def _parse_header_lines(lines: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in lines:
        match = re.match(
            r"^(File|COMPILE_RESULT|RUN_RESULT|Exit code|TIMED_OUT|BACKEND_ERROR|Duration):\s*(.*)$",
            line,
        )
        if match:
            result[match.group(1)] = match.group(2).strip()
    return result


def _marked_sections(content: str) -> tuple[dict[str, str], bool]:
    markers = list(_MARKER_RE.finditer(content))
    if not markers:
        return {}, False

    tokens = {m.group(1) for m in markers}
    # Use the first token; output produced by our formatter has one token.
    token = markers[0].group(1)
    sections: dict[str, str] = {}

    for name in ("COMPILER", "ERRORS", "OUTPUT"):
        begin = re.search(
            rf"<<<VIBETALKER:{token}:{name}:BEGIN>>>\r?\n?", content
        )
        end = re.search(rf"<<<VIBETALKER:{token}:{name}:END>>>", content)
        if begin and end and end.start() >= begin.end():
            sections[name] = content[begin.end():end.start()].rstrip("\r\n")

    return sections, len(tokens) > 0


def parse_execution_output(content: str) -> ParsedExecution:
    """Parse trusted headers and sections from tool output.

    Header fields are only read before the first section marker to prevent
    program output from spoofing status lines.
    """

    text = content if isinstance(content, str) else str(content)
    sections, marked = _marked_sections(text)

    if marked:
        first_marker = _MARKER_RE.search(text)
        header_text = text[: first_marker.start()] if first_marker else ""
        # Strip section title lines such as "Compiler output:".
        header_lines = [
            line
            for line in header_text.splitlines()
            if not re.match(
                r"^(Compiler output|Errors|Output):\s*$", line.strip()
            )
        ]
    else:
        lines = text.splitlines()
        first_section = len(lines)
        for index, line in enumerate(lines):
            if re.match(r"^(Compiler output|Errors|Output):\s*$", line.strip()):
                first_section = index
                break
        header_lines = lines[:first_section]

    headers = _parse_header_lines(header_lines)

    try:
        exit_code = int(headers["Exit code"])
    except (KeyError, ValueError):
        exit_code = None

    if marked:
        compiler_output = sections.get("COMPILER", "")
        stderr = sections.get("ERRORS", "")
        stdout = sections.get("OUTPUT", "")
    else:
        # Legacy parser for manually constructed outputs and old checkpoints.
        compiler_output = ""
        stderr = ""
        stdout = ""
        active: str | None = None
        for line in text.splitlines():
            stripped = line.strip()
            if stripped == "Compiler output:":
                active = "compiler"
                continue
            if stripped == "Errors:":
                active = "errors"
                continue
            if stripped == "Output:":
                active = "output"
                continue
            if re.match(r"^(File|COMPILE_RESULT|RUN_RESULT|Exit code):", stripped):
                active = None
                continue
            if active == "compiler":
                compiler_output += line + "\n"
            elif active == "errors":
                stderr += line + "\n"
            elif active == "output":
                stdout += line + "\n"
        compiler_output = compiler_output.rstrip("\n")
        stderr = stderr.rstrip("\n")
        stdout = stdout.rstrip("\n")

    return ParsedExecution(
        label=headers.get("File", ""),
        compile_status=headers.get("COMPILE_RESULT", ""),
        run_status=headers.get("RUN_RESULT", ""),
        exit_code=exit_code,
        compiler_output=compiler_output,
        stderr=stderr,
        stdout=stdout,
        timed_out=headers.get("TIMED_OUT", "").lower() == "true",
        backend_error=headers.get("BACKEND_ERROR", "").lower() == "true",
        marked=marked,
    )


def format_pytest_output(
    *,
    status: str,
    exit_code: int,
    output: str,
) -> str:
    """Render pytest results with a nonce-protected output section."""

    token = secrets.token_hex(8)
    body = output or ""
    return "\n".join(
        [
            f"PYTEST_RESULT: {status}",
            f"Exit code: {exit_code}",
            "Test output:",
            f"<<<VIBETALKER:{token}:PYTEST:BEGIN>>>",
            body,
            f"<<<VIBETALKER:{token}:PYTEST:END>>>",
        ]
    )


def parse_pytest_output(content: str) -> tuple[str, int | None, str]:
    """Return pytest status, exit code, and output from a tool result.

    Headers are only accepted before the nonce-protected output marker, so
    test stdout cannot forge ``PYTEST_RESULT`` or ``Exit code`` lines.
    """

    text = content if isinstance(content, str) else str(content)
    markers = list(_MARKER_RE.finditer(text))

    if markers:
        first_marker = markers[0]
        token = first_marker.group(1)
        header_text = text[: first_marker.start()]
        status = ""
        exit_code: int | None = None
        for line in header_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("PYTEST_RESULT:"):
                status = stripped.split(":", 1)[1].strip().upper()
            elif stripped.startswith("Exit code:"):
                try:
                    exit_code = int(stripped.split(":", 1)[1].strip())
                except ValueError:
                    pass

        begin = re.search(
            rf"<<<VIBETALKER:{token}:PYTEST:BEGIN>>>\r?\n?", text
        )
        end = re.search(rf"<<<VIBETALKER:{token}:PYTEST:END>>>", text)
        output = ""
        if begin and end and end.start() >= begin.end():
            output = text[begin.end() : end.start()].rstrip("\r\n")
        return status, exit_code, output

    lines = text.splitlines()
    status = ""
    exit_code: int | None = None
    output_lines: list[str] = []
    in_output = False

    for line in lines:
        stripped = line.strip()
        if not in_output and stripped.startswith("PYTEST_RESULT:"):
            status = stripped.split(":", 1)[1].strip().upper()
            continue
        if not in_output and stripped.startswith("Exit code:"):
            try:
                exit_code = int(stripped.split(":", 1)[1].strip())
            except ValueError:
                pass
            continue
        if not in_output and stripped == "Test output:":
            in_output = True
            continue
        if in_output:
            output_lines.append(line)

    return status, exit_code, "\n".join(output_lines)
