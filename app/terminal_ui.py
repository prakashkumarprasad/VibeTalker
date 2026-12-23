
import json
import re
from typing import Any

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.status import Status
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text


class VibeTerminal:

    TASK_LABELS = {
        "planner": "Analyzing request and preparing execution plan",
        "executor": "Executor is working on the requested changes",
        "approval": "Checking permissions for requested operations",
        "tools": "Executing approved tool operations",
        "reviewer": "Reviewing implementation and test evidence",
    }

    def __init__(self):
        self.console = Console()
        self.active_status = None
        self.changed_files = []
        self.test_results = []

    def banner(self):
        self.console.print(
            Panel(
                "[bold cyan]VIBETALKER[/bold cyan]\n"
                "[dim]AI Coding Agent[/dim]",
                border_style="cyan",
                expand=False,
            )
        )

    def show_request(self, query: str):
        self.console.print()
        self.console.print(
            Panel(
                Text(query),
                title="[bold cyan]Your request[/bold cyan]",
                border_style="cyan",
            )
        )

    def start_task(self, name: str):
        label = self.TASK_LABELS.get(
            name,
            f"Running {name}"
        )

        self.stop_status()

        self.active_status = Status(
            Text(label, style="bold cyan"),
            console=self.console,
            spinner="dots",
        )

        self.active_status.start()

    def stop_status(self):
        if self.active_status is not None:
            self.active_status.stop()
            self.active_status = None

    def finish_task(self, name: str, result: dict):
        self.stop_status()

        label = self.TASK_LABELS.get(
            name,
            name
        )

        if result.get("interrupts"):
            self.console.print(
                Text(
                    f"  PAUSED  {label} - approval required",
                    style="bold yellow",
                )
            )

        elif result.get("error"):
            self.console.print(
                Text(
                    f"  FAILED  {label}: {result['error']}",
                    style="bold red",
                )
            )

        else:
            self.console.print(
                Text(
                    f"  ✓  {label} completed",
                    style="green",
                )
            )

    def reset_task(self):
        """Clear task-specific information before a new request."""

        self.stop_status()
        self.changed_files.clear()
        self.test_results.clear()

    @staticmethod
    def as_dict(value: Any) -> dict:
        if isinstance(value, dict):
            return value

        if hasattr(value, "model_dump"):
            return value.model_dump()

        return {}

    def show_plan(self, plan: Any):
        plan = self.as_dict(plan)

        if not plan:
            return

        self.console.print()

        goal = plan.get("goal", "")

        if goal:
            self.console.print(
                Panel(
                    Text(str(goal)),
                    title="Execution plan",
                    border_style="blue",
                )
            )

        steps = plan.get("steps", [])

        if not steps:
            self.console.print(
                "[dim]No tool operations required.[/dim]"
            )
            return

        table = Table(
            show_header=True,
            header_style="bold cyan",
            expand=True,
        )

        table.add_column("#", width=4)
        table.add_column("Action", ratio=4)
        table.add_column("Tool", ratio=2)

        for index, step in enumerate(steps, start=1):

            step = self.as_dict(step)

            table.add_row(
                str(index),
                Text(str(step.get("description", ""))),
                Text(str(step.get("tool", "none"))),
            )

        self.console.print(table)

    @staticmethod
    def tool_summary(name: str, args: dict) -> str:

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
                "Searching project code: "
                + str(args.get("query", ""))
            ),

            "write_file": f"Creating file: {path}",

            "apply_patch": f"Updating file: {path}",

            "check_python_syntax": (
                f"Checking Python syntax: {path}"
            ),

            "run_python_file": (
                f"Running Python file: {path}"
            ),

            "run_pytest": (
                f"Running tests: {path}"
            ),
        }

        return summaries.get(
            name,
            f"Executing tool: {name}"
        )

    def show_tool_calls(self, messages):

        for message in messages:

            calls = getattr(
                message,
                "tool_calls",
                [],
            )

            for call in calls:

                name = call.get("name", "unknown")
                args = call.get("args", {})

                summary = self.tool_summary(
                    name,
                    args,
                )

                self.console.print(
                    Text(
                        f"    ↳ {summary}",
                        style="cyan",
                    )
                )

                if name in {"write_file", "apply_patch"}:

                    path = (
                        args.get("file_path")
                        or args.get("path")
                    )

                    if path and path not in self.changed_files:
                        self.changed_files.append(path)

    @staticmethod
    def message_content(message) -> str:

        content = getattr(
            message,
            "content",
            ""
        )

        if isinstance(content, str):
            return content

        return str(content)

    def show_tool_results(self, messages):

        for message in messages:

            name = getattr(
                message,
                "name",
                "unknown"
            )

            content = self.message_content(message)

            status = getattr(
                message,
                "status",
                "success"
            )

            # Do not dump file contents or sensitive tool output.
            # Show meaningful execution summaries instead.

            if name == "run_pytest":

                match = re.search(
                    r"PYTEST_RESULT:\s*(PASSED|FAILED)",
                    content,
                    re.IGNORECASE,
                )

                result = (
                    match.group(1).upper()
                    if match
                    else "COMPLETED"
                )

                test_line = next(
                    (
                        line.strip()
                        for line in content.splitlines()
                        if re.search(
                            r"\d+\s+passed|\d+\s+failed",
                            line,
                            re.IGNORECASE,
                        )
                    ),
                    "",
                )

                self.test_results.append(
                    f"{result} {test_line}".strip()
                )

                style = (
                    "green"
                    if result == "PASSED"
                    else "red"
                )

                self.console.print(
                    Text(
                        f"    {'✓' if result == 'PASSED' else '✗'} "
                        f"Tests {result}: {test_line}",
                        style=style,
                    )
                )

            elif name == "check_python_syntax":

                failed = (
                    status == "error"
                    or "syntax error" in content.lower()
                    or "error:" in content.lower()
                )

                self.console.print(
                    Text(
                        "    " + (
                            "✗ Syntax check failed"
                            if failed
                            else "✓ Syntax check passed"
                        ),
                        style="red" if failed else "green",
                    )
                )

            elif name == "write_file":

                failed = (
                    status == "error"
                    or content.lower().startswith("error")
                )

                self.console.print(
                    Text(
                        "    " + (
                            "✗ File creation failed"
                            if failed
                            else "✓ File created"
                        ),
                        style="red" if failed else "green",
                    )
                )

            elif name == "apply_patch":

                failed = (
                    status == "error"
                    or content.lower().startswith("error")
                )

                self.console.print(
                    Text(
                        "    " + (
                            "✗ File update failed"
                            if failed
                            else "✓ File updated"
                        ),
                        style="red" if failed else "green",
                    )
                )

            else:

                failed = status == "error"

                self.console.print(
                    Text(
                        f"    {'✗' if failed else '✓'} "
                        f"{name}: {'Failed' if failed else 'Completed'}",
                        style="red" if failed else "green",
                    )
                )

    def show_reviewer(self, update: dict):

        if update.get("task_complete") is True:

            self.console.print(
                Text(
                    "  ✓ Reviewer approved the completed task.",
                    style="bold green",
                )
            )

        elif update.get("review_feedback"):

            self.console.print(
                Panel(
                    Text(
                        str(update["review_feedback"])[:1500]
                    ),
                    title="Reviewer feedback",
                    border_style="yellow",
                )
            )

    def handle_stream_part(self, part: dict):

        event_type = part.get("type")
        data = part.get("data", {})

        if event_type == "tasks":

            name = data.get("name", "unknown")

            # Task start event.
            if "input" in data:

                self.start_task(name)

            # Task result event.
            elif "result" in data or "error" in data:

                self.finish_task(name, data)

        elif event_type == "updates":

            if not isinstance(data, dict):
                return

            for node_name, update in data.items():

                if not isinstance(update, dict):
                    continue

                if node_name == "planner":

                    self.show_plan(
                        update.get("task_plan")
                    )

                elif node_name == "executor":

                    self.show_tool_calls(
                        update.get("messages", [])
                    )

                elif node_name == "tools":

                    self.show_tool_results(
                        update.get("messages", [])
                    )

                elif node_name == "reviewer":

                    self.show_reviewer(update)

    def show_approval(self, payload):

        formatted = json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            default=str,
        )

        self.console.print(
            Panel(
                Syntax(
                    formatted,
                    "json",
                    word_wrap=True,
                ),
                title="Human approval required",
                border_style="yellow",
            )
        )

    def ask_approval(self) -> str:

        return self.console.input(
            "[bold yellow]Approve these operations? (y/N): [/]"
        ).strip().lower()

    def show_final_response(self, response: str):

        self.stop_status()

        if not response:
            return

        self.console.print()
        self.console.print(
            Panel(
                Markdown(response),
                title="[bold green]VibeTalker[/bold green]",
                border_style="green",
                padding=(1, 2),
            )
        )

    def show_summary(self):

        if self.changed_files:

            self.console.print(
                Panel(
                    "\n".join(
                        f"✓ {path}"
                        for path in self.changed_files
                    ),
                    title="Files changed",
                    border_style="green",
                )
            )

        if self.test_results:

            for result in self.test_results:
                self.console.print(
                    Text(f"  {result}", style="green")
                )

    def show_error(self, error: str):

        self.stop_status()

        self.console.print(
            Panel(
                Text(error),
                title="Execution error",
                border_style="red",
            )
        )
