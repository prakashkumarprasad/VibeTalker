import json
import logging
import re
import threading
from typing import Any

from rich.console import Group
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.widgets import Button, Footer, Input, Markdown, Static

from .cancellation import CancellationToken
from .config import GROQ_MODEL, WORKSPACE_ROOT
from .execution.outputs import (
    parse_execution_output,
    parse_pytest_output,
)
from .guardrails.terminal_output import is_execution_failure
from .observability.redaction import redact_sensitive_text


logger = logging.getLogger(__name__)

SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def get_field(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field from a dict or an object."""

    if isinstance(obj, dict):
        return obj.get(name, default)

    return getattr(obj, name, default)


class VibeTerminal(App):
    """OpenCode-style full-screen terminal UI for VibeTalker."""

    CSS = """
    Screen {
        background: #0b0f14;
        color: #d8dee9;
    }

    #app-header {
        height: auto;
        min-height: 1;
        background: #11161d;
        padding: 0 1;
    }

    #app-header Static {
        width: auto;
        margin-right: 2;
    }

    #app-title {
        color: #8bd5ca;
        text-style: bold;
    }

    #app-model, #app-workspace, #app-tracing {
        color: #7a8899;
    }

    #conversation {
        height: 1fr;
        padding: 1 2;
        scrollbar-size-vertical: 1;
    }

    #status {
        height: 1;
        padding: 0 2;
        color: #8bd5ca;
        background: #0b0f14;
    }

    #approval-area {
        height: auto;
        margin: 0 1;
    }

    #prompt {
        margin: 0 1;
        border: round #2d3a48;
        background: #11161d;
        color: #e6edf3;
    }

    #prompt:focus {
        border: round #8bd5ca;
    }

    Footer {
        background: #11161d;
        color: #7a8899;
    }

    .user-message {
        border-left: thick #8bd5ca;
        background: #11161d;
        padding: 0 1;
        margin: 1 0 0 0;
    }

    .assistant-message {
        border: round #2f6f5e;
        padding: 1 2;
        margin: 1 0;
        background: #0f151c;
    }

    .message-title {
        color: #8bd5ca;
        text-style: bold;
    }

    .plan-panel, .review-panel, .summary-panel, .error-panel {
        height: auto;
        margin: 1 0;
    }

    .notice {
        color: #7a8899;
        margin: 0 0 0 1;
    }

    .tool-card {
        height: auto;
        color: #a9b8c8;
        padding: 0 1;
        margin: 0 0 0 1;
    }

    .approval-panel {
        border: round #e5c07b;
        background: #151a21;
        padding: 1 2;
        height: auto;
    }

    #approval-buttons {
        height: 3;
        margin-top: 1;
    }

    #approval-buttons Button {
        margin-right: 2;
    }
    """

    BINDINGS = [
        Binding("ctrl+v", "voice", "Voice"),
        Binding("ctrl+q", "quit", "Quit"),
        Binding("escape", "cancel", "Cancel"),
    ]

    TASK_LABELS = {
        "planner": "Analyzing request and preparing execution plan",
        "executor": "Executor is working on the requested changes",
        "approval": "Checking permissions for requested operations",
        "tools": "Executing approved tool operations",
        "fixer": "Fixer is analyzing the failure",
        "reviewer": "Reviewing implementation and test evidence",
    }

    def __init__(
        self,
        task_handler,
        voice_handler,
        tracing_enabled: bool = False,
        session_id: str = "",
    ):
        super().__init__()

        self._task_handler = task_handler
        self._voice_handler = voice_handler
        self._tracing_enabled = tracing_enabled
        self._session_id = session_id or ""

        self._thread_id = threading.get_ident()

        self.busy = False
        self._quitting = False

        self.changed_files = []
        self.test_results = []

        self._pending_tools = {}
        self._active_tasks = 0
        self._status_label = ""
        self._spinner_index = 0
        self._spinner_timer = None
        self._cancel_token: CancellationToken | None = None

        self._approval_pending = None

    # ==========================================================
    # LAYOUT
    # ==========================================================

    def compose(self) -> ComposeResult:
        with Horizontal(id="app-header"):
            yield Static("VIBETALKER", id="app-title")
            yield Static(
                f"model: {GROQ_MODEL}",
                id="app-model"
            )
            yield Static(
                f"cwd: {WORKSPACE_ROOT}",
                id="app-workspace"
            )
            yield Static(
                "tracing: on" if self._tracing_enabled else "tracing: off",
                id="app-tracing"
            )
            if self._session_id:
                yield Static(
                    f"session: {self._session_id[:8]}",
                    id="app-session"
                )

        yield VerticalScroll(id="conversation")
        yield Static("", id="status")
        yield Container(id="approval-area")
        yield Input(
            placeholder=(
                "Ask VibeTalker to build or fix something "
                "(/voice to speak, /exit to quit, Esc to cancel)"
            ),
            id="prompt"
        )
        yield Footer()

    def _update_header_for_width(self, width: int | None = None) -> None:
        """Keep the header readable on narrow terminals."""

        try:
            width = width or self.size.width
            workspace = self.query_one("#app-workspace", Static)
            model = self.query_one("#app-model", Static)
            tracing = self.query_one("#app-tracing", Static)

            full_workspace = f"cwd: {WORKSPACE_ROOT}"
            if width < 70:
                workspace.update("")
                model.update("")
                tracing.update("trace" if self._tracing_enabled else "")
            elif width < 110:
                workspace.update(
                    "cwd: …" + str(WORKSPACE_ROOT)[-28:]
                )
                model.update(f"model: {GROQ_MODEL[:24]}")
                tracing.update(
                    "tracing: on" if self._tracing_enabled else "tracing: off"
                )
            else:
                workspace.update(full_workspace)
                model.update(f"model: {GROQ_MODEL}")
                tracing.update(
                    "tracing: on" if self._tracing_enabled else "tracing: off"
                )
        except Exception:
            logger.debug("Could not update header layout", exc_info=True)

    def on_resize(self, event) -> None:
        size = getattr(event, "size", None)
        self._update_header_for_width(getattr(size, "width", None))

    def on_mount(self) -> None:
        self._thread_id = threading.get_ident()

        self.query_one("#approval-area").styles.display = "none"

        self._spinner_timer = self.set_interval(
            0.12,
            self._tick_spinner
        )

        self.query_one("#prompt", Input).focus()
        self._update_header_for_width()

    @property
    def cancellation_token(self) -> CancellationToken | None:
        return self._cancel_token

    def cancel_active_work(self) -> None:
        """Best-effort cancellation of workers, pending approval, and audio."""

        token = self._cancel_token
        if token is not None:
            token.cancel()

        pending = self._approval_pending
        if pending:
            try:
                pending["holder"]["decision"] = "reject"
                pending["event"].set()
            except Exception:
                logger.debug(
                    "Could not resolve pending approval during cleanup",
                    exc_info=True,
                )

        try:
            cancel_all = getattr(self.workers, "cancel_all", None)
            if callable(cancel_all):
                cancel_all()
        except Exception:
            logger.debug("Could not cancel Textual workers", exc_info=True)

    def on_unmount(self) -> None:
        self._quitting = True
        self.cancel_active_work()

    # ==========================================================
    # THREAD HELPERS
    # ==========================================================

    @property
    def is_quitting(self) -> bool:
        return self._quitting

    def _dispatch(self, callback, *args) -> None:
        """Run UI code on Textual's main thread without silently losing errors."""

        if self._quitting:
            return

        if threading.get_ident() == self._thread_id:
            try:
                callback(*args)
            except Exception:
                logger.exception(
                    "UI callback failed: %s",
                    getattr(callback, "__name__", repr(callback)),
                )
        else:
            try:
                self.call_from_thread(callback, *args)
            except Exception:
                logger.exception(
                    "Could not dispatch UI callback: %s",
                    getattr(callback, "__name__", repr(callback)),
                )

    def _mount_widget(self, widget) -> None:
        conversation = self.query_one("#conversation", VerticalScroll)

        conversation.mount(widget)

        self.call_after_refresh(
            conversation.scroll_end,
            animate=False
        )

    # ==========================================================
    # SPINNER / STATUS
    # ==========================================================

    def _tick_spinner(self) -> None:
        if not self._status_label:
            return

        frame = SPINNER_FRAMES[
            self._spinner_index % len(SPINNER_FRAMES)
        ]

        self._spinner_index += 1

        try:
            status = self.query_one("#status", Static)
            status.update(f"{frame} {self._status_label}")
        except Exception:
            pass

    def _start_task(self, name: str) -> None:
        label = self.TASK_LABELS.get(
            name,
            f"Running {name}"
        )

        self._active_tasks += 1
        self._status_label = label

    def _finish_task(self, name: str, result: dict) -> None:
        self._active_tasks = max(0, self._active_tasks - 1)

        if result.get("error"):
            label = self.TASK_LABELS.get(name, name)
            self._show_notice(
                f"✗ {label}: {result['error']}"
            )

        if self._active_tasks == 0 and not self._approval_pending:
            self._clear_status()

    def _set_status_label(self, text: str) -> None:
        self._status_label = text or ""

        if not self._status_label:
            self._clear_status()
            return

        frame = SPINNER_FRAMES[
            self._spinner_index % len(SPINNER_FRAMES)
        ]

        self.query_one("#status", Static).update(
            f"{frame} {self._status_label}"
        )

    def _clear_status(self) -> None:
        self._status_label = ""

        try:
            self.query_one("#status", Static).update("")
        except Exception:
            pass

    def set_status(self, text: str) -> None:
        self._dispatch(self._set_status_label, text)

    def stop_status(self) -> None:
        self._dispatch(self._clear_status)

    # ==========================================================
    # MESSAGES
    # ==========================================================

    def _show_request(self, query: str) -> None:
        content = Text()

        content.append("You\n", style="bold #8bd5ca")
        content.append(query)

        self._mount_widget(
            Static(content, classes="user-message")
        )

    def show_request(self, query: str) -> None:
        self._dispatch(self._show_request, query)

    def _show_notice(self, message: str) -> None:
        safe_message = redact_sensitive_text(str(message))
        self._mount_widget(
            Static(
                Text(safe_message, style="#7a8899"),
                classes="notice"
            )
        )

    def show_notice(self, message: str) -> None:
        self._dispatch(self._show_notice, message)

    def _show_error(self, error: str) -> None:
        self._clear_status()
        safe_error = redact_sensitive_text(str(error))

        self._mount_widget(
            Static(
                Panel(
                    Text(safe_error),
                    title="Execution error",
                    border_style="red"
                ),
                classes="error-panel"
            )
        )

    def show_error(self, error: str) -> None:
        self._dispatch(self._show_error, error)

    def _show_final_response(self, response: str) -> None:
        if not response:
            return

        block = Container(
            Static(
                "VibeTalker",
                classes="message-title"
            ),
            Markdown(response),
            classes="assistant-message"
        )

        self._mount_widget(block)

    def show_final_response(self, response: str) -> None:
        self._dispatch(self._show_final_response, response)

    def _reset_task(self) -> None:
        self.changed_files.clear()
        self.test_results.clear()
        self._pending_tools.clear()

    def reset_task(self) -> None:
        self._dispatch(self._reset_task)

    # ==========================================================
    # PLAN / REVIEWER / SUMMARY
    # ==========================================================

    @staticmethod
    def as_dict(value: Any) -> dict:
        if isinstance(value, dict):
            return value

        if hasattr(value, "model_dump"):
            return value.model_dump()

        return {}

    def _show_plan(self, plan: Any) -> None:
        plan = self.as_dict(plan)

        if not plan:
            return

        goal = str(plan.get("goal", ""))
        steps = plan.get("steps", [])

        body = []

        if goal:
            body.append(Text(goal))

        if steps:
            table = Table(
                show_header=True,
                header_style="bold cyan",
                expand=True
            )

            table.add_column("#", width=4)
            table.add_column("Action", ratio=4)
            table.add_column("Tool", ratio=2)

            for index, step in enumerate(steps, start=1):
                step = self.as_dict(step)

                table.add_row(
                    str(index),
                    str(step.get("description", "")),
                    str(step.get("tool", "none"))
                )

            body.append(table)
        else:
            body.append(
                Text(
                    "No tool operations required.",
                    style="dim"
                )
            )

        self._mount_widget(
            Static(
                Panel(
                    Group(*body),
                    title="Execution plan",
                    border_style="blue"
                ),
                classes="plan-panel"
            )
        )

    def show_plan(self, plan: Any) -> None:
        self._dispatch(self._show_plan, plan)

    def _show_reviewer(self, update: dict) -> None:
        if update.get("task_complete") is True:
            self._show_notice("✓ Reviewer approved the completed task.")
        elif update.get("review_feedback"):
            self._mount_widget(
                Static(
                    Panel(
                        Text(
                            str(update["review_feedback"])[:1500]
                        ),
                        title="Reviewer feedback",
                        border_style="yellow"
                    ),
                    classes="review-panel"
                )
            )

    def _show_summary(self) -> None:
        if self.changed_files:
            body = Text()

            for path in self.changed_files:
                body.append(f"✓ {path}\n", style="green")

            self._mount_widget(
                Static(
                    Panel(
                        body,
                        title="Files changed",
                        border_style="green"
                    ),
                    classes="summary-panel"
                )
            )

        if self.test_results:
            body = Text()

            for result in self.test_results:
                body.append(f"{result}\n", style="cyan")

            self._mount_widget(
                Static(
                    Panel(
                        body,
                        title="Tests",
                        border_style="cyan"
                    ),
                    classes="summary-panel"
                )
            )

    def show_summary(self) -> None:
        self._dispatch(self._show_summary)

    # ==========================================================
    # TOOL CALLS
    # ==========================================================

    @staticmethod
    def tool_summary(name: str, args: dict) -> str:
        if not isinstance(args, dict):
            args = {}
        path = (
            args.get("file_path")
            or args.get("test_path")
            or args.get("directory")
            or args.get("path")
            or "project"
        )

        summaries = {
            "list_files": f"Inspecting directory: {path}",
            "read_file": f"Reading file: {path}",
            "search_code": (
                "Searching project code: " + str(args.get("query", ""))
            ),
            "write_file": f"Creating file: {path}",
            "apply_patch": f"Updating file: {path}",
            "rollback_patch": (
                "Restoring backup: " + str(args.get("backup_id", ""))
            ),
            "check_python_syntax": f"Checking Python syntax: {path}",
            "run_python_file": f"Running Python file: {path}",
            "compile_and_run": f"Compiling and running: {path}",
            "run_pytest": f"Running tests: {path}",
        }

        return summaries.get(name, f"Executing tool: {name}")

    def _show_tool_calls(self, messages) -> None:
        for message in messages or []:

            calls = get_field(message, "tool_calls", []) or []

            for call in calls:
                if not isinstance(call, dict):
                    continue

                name = call.get("name", "unknown")
                args = call.get("args", {}) or {}
                if not isinstance(args, dict):
                    args = {}

                summary = self.tool_summary(name, args)

                card = Static(
                    Text(f"↳ {summary}", style="#8bd5ca"),
                    classes="tool-card"
                )

                self._mount_widget(card)

                call_id = call.get("id")

                if call_id:
                    self._pending_tools[call_id] = {
                        "widget": card,
                        "summary": summary
                    }

    @staticmethod
    def _compile_result_text(content: str) -> tuple[bool, str]:
        parsed = parse_execution_output(content)
        failed = is_execution_failure(content) or parsed.timed_out or parsed.backend_error

        if not failed:
            if parsed.compile_status in {"PASSED", "SKIPPED"} and parsed.run_status == "PASSED":
                if parsed.compile_status == "PASSED":
                    return True, "Compiled and ran successfully"
                return True, "Ran successfully"
            return False, "Execution result was not trusted"

        detail = ""

        diagnostic = "\n".join(
            part for part in (parsed.compiler_output, parsed.stderr) if part
        )
        for line in diagnostic.splitlines():
            stripped = line.strip()
            if stripped:
                detail = stripped[:140]
                break

        if parsed.timed_out:
            reason = "Timed out"
        elif parsed.backend_error or "Execution blocked:" in (parsed.stderr or ""):
            reason = "Blocked"
        elif parsed.compile_status == "FAILED":
            reason = "Compile failed"
        elif parsed.run_status == "FAILED":
            reason = "Run failed"
        else:
            reason = "Execution failed"

        if detail:
            return False, f"{reason}: {redact_sensitive_text(detail)}"

        return False, reason

    def _update_tool_card(
        self,
        message,
        success: bool,
        result_text: str
    ) -> None:
        call_id = get_field(message, "tool_call_id")

        pending = self._pending_tools.pop(call_id, None) if call_id else None

        color = "#4caf7d" if success else "#e06c75"
        mark = "✓" if success else "✗"

        if pending:
            text = Text()
            text.append(
                f"↳ {pending['summary']}\n",
                style="#8bd5ca"
            )
            text.append(
                f"   {mark} {result_text}",
                style=color
            )
            pending["widget"].update(text)
        else:
            text = Text()
            text.append(
                f"↳ {get_field(message, 'name', 'tool')}\n",
                style="#8bd5ca"
            )
            text.append(
                f"   {mark} {result_text}",
                style=color
            )
            self._mount_widget(
                Static(text, classes="tool-card")
            )

    def _record_changed_file(self, content: str) -> None:
        """Record a file only after a successful tool result."""

        stripped = content.strip()
        if ":" not in stripped:
            return
        path = stripped.split(":", 1)[1].strip().splitlines()[0].strip()
        if path and path not in self.changed_files:
            self.changed_files.append(path)

    def _show_tool_results(self, messages) -> None:
        for message in messages or []:

            name = get_field(message, "name", "unknown") or "unknown"
            content = str(get_field(message, "content", "") or "")
            status = get_field(message, "status", "success")

            if name == "compile_and_run":
                success, summary = self._compile_result_text(content)
                self._update_tool_card(message, success, summary)

            elif name == "run_pytest":
                pytest_status, exit_code, output = parse_pytest_output(content)
                result = pytest_status or "UNKNOWN"
                test_line = next(
                    (
                        line.strip()
                        for line in output.splitlines()
                        if re.search(
                            r"\d+\s+passed|\d+\s+failed",
                            line,
                            re.IGNORECASE
                        )
                    ),
                    ""
                )

                self.test_results.append(
                    f"{result} {test_line}".strip()
                )

                passed = result == "PASSED" and exit_code == 0
                self._update_tool_card(
                    message,
                    passed,
                    f"Tests {result}: {test_line}".strip()
                )

            elif name == "run_python_file":
                parsed = parse_execution_output(content)
                failed = (
                    status == "error"
                    or parsed.run_status != "PASSED"
                    or parsed.exit_code != 0
                    or parsed.timed_out
                    or parsed.backend_error
                )

                self._update_tool_card(
                    message,
                    not failed,
                    "Python execution failed" if failed
                    else "Python execution passed"
                )

            elif name == "check_python_syntax":
                failed = (
                    status == "error"
                    or not content.strip().startswith("Syntax check passed:")
                )

                self._update_tool_card(
                    message,
                    not failed,
                    "Syntax check failed" if failed else "Syntax check passed"
                )

            elif name == "write_file":
                failed = (
                    status == "error"
                    or not content.strip().startswith("File successfully created:")
                )

                if not failed:
                    self._record_changed_file(content)

                self._update_tool_card(
                    message,
                    not failed,
                    "File creation failed" if failed else "File created"
                )

            elif name == "apply_patch":
                failed = (
                    status == "error"
                    or not content.strip().startswith("File successfully modified:")
                )

                if not failed:
                    self._record_changed_file(content)

                self._update_tool_card(
                    message,
                    not failed,
                    "File update failed" if failed else "File updated"
                )

            elif name == "rollback_patch":
                failed = (
                    status == "error"
                    or not content.strip().startswith("File successfully restored:")
                )

                self._update_tool_card(
                    message,
                    not failed,
                    "Rollback failed" if failed else "File restored"
                )

            else:
                failed = (
                    status == "error"
                    or content.strip().startswith(
                        ("Error:", "Blocked:", "Access denied:")
                    )
                )

                self._update_tool_card(
                    message,
                    not failed,
                    f"{name}: {'Failed' if failed else 'Completed'}"
                )

    # ==========================================================
    # STREAM EVENTS
    # ==========================================================

    def _handle_stream_part(self, part: dict) -> None:
        event_type = part.get("type")
        data = part.get("data", {})

        if event_type == "tasks":
            name = data.get("name", "unknown")

            if "input" in data:
                self._start_task(name)
            elif "result" in data or "error" in data:
                self._finish_task(name, data)

        elif event_type == "updates":
            if not isinstance(data, dict):
                return

            for node_name, update in data.items():

                if not isinstance(update, dict):
                    continue

                if node_name == "planner":
                    self._show_plan(update.get("task_plan"))

                elif node_name == "executor":
                    self._show_tool_calls(
                        update.get("messages", [])
                    )

                elif node_name == "tools":
                    self._show_tool_results(
                        update.get("messages", [])
                    )

                elif node_name == "fixer":
                    fixer_messages = update.get("messages", [])

                    self._show_tool_calls(fixer_messages)

                    for message in fixer_messages:
                        if get_field(message, "content"):
                            self._show_notice(
                                "Fixer: " + str(
                                    get_field(message, "content")
                                )
                            )

                elif node_name == "reviewer":
                    self._show_reviewer(update)

    def handle_stream_part(self, part: dict) -> None:
        self._dispatch(self._handle_stream_part, part)

    # ==========================================================
    # HUMAN APPROVAL
    # ==========================================================

    def _approval_body(self, payload) -> Group:
        parts = []

        if isinstance(payload, dict):
            message = payload.get("message")
            if message:
                parts.append(
                    Text(
                        redact_sensitive_text(str(message)),
                        style="bold",
                    )
                )

            actions = payload.get("actions") or []
            for action in actions:
                if not isinstance(action, dict):
                    continue
                tool_name = str(action.get("tool", "unknown"))
                required = bool(action.get("requires_approval", True))
                title = (
                    f"\nTool: {tool_name} "
                    f"({'approval required' if required else 'automatic'})"
                )
                parts.append(Text(title, style="bold #e5c07b"))

                diff = action.get("diff")
                if isinstance(diff, str) and diff.strip():
                    parts.append(Text("Proposed diff:", style="bold"))
                    parts.append(
                        Syntax(
                            redact_sensitive_text(diff[:8000]),
                            "diff",
                            word_wrap=True,
                        )
                    )
                else:
                    arguments = action.get("arguments", {})
                    try:
                        rendered = json.dumps(
                            arguments,
                            indent=2,
                            ensure_ascii=False,
                            default=str,
                        )
                    except Exception:
                        rendered = str(arguments)
                    parts.append(
                        Syntax(
                            redact_sensitive_text(rendered[:8000]),
                            "json",
                            word_wrap=True,
                        )
                    )

            extra = {
                key: value
                for key, value in payload.items()
                if key not in {"message", "actions", "options"}
            }
            if extra:
                try:
                    rendered = json.dumps(
                        extra,
                        indent=2,
                        ensure_ascii=False,
                        default=str,
                    )
                except Exception:
                    rendered = str(extra)
                parts.append(
                    Syntax(
                        redact_sensitive_text(rendered[:4000]),
                        "json",
                        word_wrap=True,
                    )
                )
        else:
            try:
                rendered = json.dumps(
                    payload,
                    indent=2,
                    ensure_ascii=False,
                    default=str,
                )
            except Exception:
                rendered = str(payload)
            parts.append(
                Syntax(
                    redact_sensitive_text(rendered[:8000]),
                    "json",
                    word_wrap=True,
                )
            )

        if not parts:
            parts.append(Text("Review the requested actions."))

        return Group(*parts)

    def _show_approval_ui(self, payload, event, holder) -> None:
        if self._quitting:
            event.set()
            return

        area = self.query_one("#approval-area", Container)

        area.remove_children()

        approve_button = Button(
            "Approve",
            id="approve-btn",
            variant="success"
        )

        reject_button = Button(
            "Reject",
            id="reject-btn",
            variant="error"
        )

        buttons = Horizontal(
            approve_button,
            reject_button,
            id="approval-buttons"
        )

        panel = Container(
            Static(
                Panel(
                    self._approval_body(payload),
                    title="Human approval required",
                    border_style="yellow"
                )
            ),
            buttons,
            classes="approval-panel"
        )

        self._approval_pending = {
            "event": event,
            "holder": holder
        }

        area.styles.display = "block"
        area.mount(panel)

        self.call_after_refresh(approve_button.focus)

        conversation = self.query_one("#conversation", VerticalScroll)
        self.call_after_refresh(conversation.scroll_end, animate=False)

    def _hide_approval(self) -> None:
        try:
            area = self.query_one("#approval-area", Container)

            area.remove_children()
            area.styles.display = "none"
        except Exception:
            logger.debug("Could not hide approval UI", exc_info=True)

        self._approval_pending = None

        if not self.busy and not self._quitting:
            try:
                self.query_one("#prompt", Input).focus()
            except Exception:
                pass

    def _resolve_approval(self, decision: str) -> None:
        pending = self._approval_pending

        if not pending:
            return

        # Clear first so rapid double-click or key repeat is ignored.
        self._approval_pending = None

        pending["holder"]["decision"] = decision
        pending["event"].set()

        label = "APPROVED" if decision == "approve" else "REJECTED"
        color = "#4caf7d" if decision == "approve" else "#e06c75"

        self._mount_widget(
            Static(
                Text(f"Decision: {label}", style=f"bold {color}"),
                classes="notice"
            )
        )
        self._hide_approval()

    def request_approval(self, payload) -> str:
        """
        Called from the worker thread. Blocks until the user clicks
        Approve/Reject or presses y/n, or the task is cancelled.
        """

        event = threading.Event()
        holder = {"decision": "reject"}

        if self._quitting:
            return "reject"

        try:
            self.call_from_thread(
                self._show_approval_ui,
                payload,
                event,
                holder
            )
        except Exception:
            logger.exception("Could not display approval prompt")
            return "reject"

        try:
            while not event.wait(0.1):
                if self._quitting:
                    return "reject"
                token = self._cancel_token
                if token is not None and token.is_cancelled():
                    holder["decision"] = "reject"
                    return "reject"

            return holder["decision"]
        finally:
            try:
                self.call_from_thread(self._hide_approval)
            except Exception:
                logger.debug(
                    "Could not hide approval prompt during cleanup",
                    exc_info=True,
                )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id

        if button_id == "approve-btn":
            self._resolve_approval("approve")
        elif button_id == "reject-btn":
            self._resolve_approval("reject")

    def on_key(self, event) -> None:
        if not self._approval_pending:
            return

        if event.key == "y":
            event.stop()
            self._resolve_approval("approve")
        elif event.key in {"n", "escape"}:
            event.stop()
            self._resolve_approval("reject")

    # ==========================================================
    # INPUT / WORKERS
    # ==========================================================

    def set_input_text(self, text: str) -> None:
        def apply():
            prompt = self.query_one("#prompt", Input)
            prompt.value = text or ""
            prompt.focus()

        self._dispatch(apply)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        prompt = self.query_one("#prompt", Input)

        value = event.value.strip()
        prompt.value = ""

        if not value or self.busy:
            return

        if value in {"/exit", "/quit"}:
            self.exit()
            return

        if value == "/voice":
            self.action_voice()
            return

        self.start_query(value)

    def action_voice(self) -> None:
        if self.busy:
            return

        self.busy = True
        self._cancel_token = CancellationToken()
        self.query_one("#prompt", Input).disabled = True
        self._set_status_label("Listening...")

        self.run_voice_worker()

    def action_quit(self) -> None:
        self.cancel_active_work()
        self.exit()

    def action_cancel(self) -> None:
        """Cancel the active task/approval or clear a pending prompt."""

        if self._approval_pending:
            self._resolve_approval("reject")
            return

        if self.busy:
            token = self._cancel_token
            if token is not None:
                token.cancel()
            self._set_status_label("Cancelling...")

    def start_query(self, query: str) -> None:
        if self.busy:
            return

        self.busy = True
        self._cancel_token = CancellationToken()
        self.query_one("#prompt", Input).disabled = True

        self.run_task_worker(query)

    def _finish_turn(self) -> None:
        self.busy = False
        self._cancel_token = None

        if self._quitting:
            return

        try:
            prompt = self.query_one("#prompt", Input)
            prompt.disabled = False
            prompt.focus()
        except Exception:
            logger.debug("Could not restore prompt focus", exc_info=True)

        self._clear_status()

    @work(thread=True)
    def run_task_worker(self, query: str) -> None:
        try:
            self._task_handler(query, self)
        except Exception as exc:
            logger.exception("Task worker failed")
            self.show_error(
                redact_sensitive_text(f"{type(exc).__name__}: {exc}")
            )
        finally:
            self._dispatch(self._finish_turn)

    @work(thread=True)
    def run_voice_worker(self) -> None:
        try:
            self._voice_handler(self)
        except Exception as exc:
            logger.exception("Voice worker failed")
            self.show_error(
                redact_sensitive_text(f"{type(exc).__name__}: {exc}")
            )
        finally:
            self._dispatch(self._finish_turn)
