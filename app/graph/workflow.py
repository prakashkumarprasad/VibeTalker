"""LangGraph workflow with approval binding, guarded tools, and bounded loops."""

import hashlib
import logging
import re
from typing import Any, Literal

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt

from .state import State
from ..agents.planner import planner_node
from ..agents.coder import coder_node, MAX_EXECUTOR_STEPS, MAX_TOOL_CALLS_PER_BATCH
from ..agents.reviewer import reviewer_node, MAX_REVIEW_ATTEMPTS
from ..agents.fixer import fixer_node, MAX_FIX_ATTEMPTS
from ..cancellation import current_token
from ..guardrails.approval import (
    build_approval_binding,
    requires_human_approval,
    verify_approval_binding,
)
from ..guardrails.path_validator import resolve_workspace_path
from ..guardrails.terminal_output import is_repairable_failure
from ..observability.redaction import redact_sensitive_text
from ..tools import TOOLS
from ..tools.filesystem import preview_patch_diff


logger = logging.getLogger(__name__)

_TOOL_MAP = {tool.name: tool for tool in TOOLS}
_BACKUP_ID_RE = re.compile(r"(?m)^Backup ID:\s*([0-9a-f]{32})\s*$")
_REPAIRABLE_TOOL_NAMES = {"compile_and_run", "run_python_file"}


def preview_value(value: Any, limit: int = 1200) -> Any:
    """
    Make tool arguments suitable for human review.
    Large values are truncated for display only.
    """

    if isinstance(value, str):
        if len(value) > limit:
            return value[:limit] + "... [truncated]"
        return value

    if isinstance(value, dict):
        return {
            str(key): preview_value(item, limit)
            for key, item in list(value.items())[:25]
        }

    if isinstance(value, (list, tuple)):
        return [
            preview_value(item, limit)
            for item in value[:15]
        ]

    if value is None or isinstance(value, (int, float, bool)):
        return value

    return str(value)[:limit]


def _rejection_messages(tool_calls: list, content: str) -> list:
    rejection_messages = []
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id:
            continue
        rejection_messages.append(
            ToolMessage(
                content=content,
                tool_call_id=call_id,
                name=call.get("name", "unknown"),
            )
        )
    return rejection_messages


def approval_node(state: State):

    logger.info("Checking tool approval requirements...")

    last_message = state["messages"][-1]

    tool_calls = list(
        getattr(last_message, "tool_calls", []) or []
    )

    if not tool_calls:
        return {
            "approval_status": "not_required",
            "approval_binding": {},
        }

    try:
        binding = build_approval_binding(tool_calls)
    except ValueError as exc:
        logger.warning("Malformed tool call batch rejected: %s", exc)
        return {
            "approval_status": "rejected",
            "approval_binding": {},
            "messages": [
                AIMessage(
                    content=(
                        "The requested tool batch was malformed and was "
                        "blocked before execution."
                    )
                )
            ],
        }

    sensitive_calls = [
        call
        for call in tool_calls
        if requires_human_approval(call.get("name", ""))
    ]

    # No sensitive operations: continue automatically.
    if not sensitive_calls:
        return {
            "approval_status": "not_required",
            "approval_binding": {},
        }

    actions = []

    for call in tool_calls:

        tool_name = call.get("name", "unknown")
        args = call.get("args", {}) or {}

        action = {
            "tool": tool_name,
            "requires_approval": requires_human_approval(tool_name),
            "arguments": preview_value(args)
        }

        if tool_name == "apply_patch" and isinstance(args, dict):
            try:
                diff = preview_patch_diff(
                    args.get("file_path", ""),
                    args.get("old_text", ""),
                    args.get("new_text", ""),
                )
                if diff:
                    action["diff"] = diff[:8000]
            except Exception:
                # The approval prompt still shows the raw arguments.
                logger.debug(
                    "Could not build patch diff preview for approval",
                    exc_info=True,
                )

        actions.append(action)

    logger.info("Human approval required.")

    # Pause graph execution and wait for human input.
    decision = interrupt({
        "type": "tool_approval",
        "message": (
            "VibeTalker wants to perform sensitive operations. "
            "Review the requested actions before proceeding."
        ),
        "actions": actions,
        "options": ["approve", "reject"],
        "approval_scope": (
            "This decision applies to the entire pending tool batch."
        ),
        "tool_call_count": len(tool_calls),
    })

    # Only an explicit approval allows execution.
    approved = (
        isinstance(decision, dict)
        and decision.get("decision") == "approve"
    )

    if approved:

        logger.info("Human approved the operation.")

        return {
            "approval_status": "approved",
            "approval_binding": binding,
        }

    # Reject the complete batch.
    rejection_messages = _rejection_messages(
        tool_calls,
        "The user rejected this operation. The tool was NOT executed.",
    )
    rejection_messages.append(
        AIMessage(
            content=(
                "I did not execute the requested sensitive operations "
                "because approval was denied. "
                "No tools in this batch were executed."
            )
        )
    )

    logger.info("Operation rejected. Nothing was executed.")

    return {
        "approval_status": "rejected",
        "approval_binding": {},
        "messages": rejection_messages
    }


def _blocked_tool_messages(tool_calls: list, reason: str) -> list[ToolMessage]:
    messages = []
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id:
            continue
        messages.append(
            ToolMessage(
                content=reason,
                tool_call_id=call_id,
                name=str(call.get("name", "unknown")),
            )
        )
    return messages


def _verify_patch_base(state: State, file_path: Any) -> str:
    """Return an error string if the fixer's base file changed."""

    expected_hash = state.get("patch_base_hash") or ""
    expected_file = state.get("patch_base_hash_file") or ""
    if not expected_hash:
        return ""

    if not isinstance(file_path, str) or not file_path.strip():
        return "Blocked: patch file path is missing."

    if expected_file and file_path.replace("\\", "/") != expected_file.replace("\\", "/"):
        return (
            "Blocked: the patched file does not match the file the Fixer "
            "analyzed."
        )

    try:
        path = resolve_workspace_path(file_path, must_exist=True)
        current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    except (ValueError, FileNotFoundError, OSError):
        return "Blocked: the Fixer's target file could not be verified."

    if current_hash != expected_hash:
        return (
            "Blocked: the file changed after the Fixer analyzed it; "
            "the stale patch was not applied."
        )

    return ""


def _record_patch_history(
    state: State,
    history: list,
    name: str,
    args: dict,
    content: str,
    call_id: str,
) -> bool:
    changed = False

    if not content.startswith("File successfully"):
        return False

    if name == "apply_patch":
        file_path = content.split(":", 1)[1].strip().splitlines()[0] if ":" in content else args.get("file_path", "")
        match = _BACKUP_ID_RE.search(content)
        history.append(
            {
                "action": "apply_patch",
                "file": file_path,
                "backup_id": match.group(1) if match else "",
                "tool_call_id": call_id,
            }
        )
        changed = True

    elif name == "rollback_patch":
        history.append(
            {
                "action": "rollback_patch",
                "backup_id": str(args.get("backup_id", "")),
                "tool_call_id": call_id,
            }
        )
        changed = True

    return changed


def guarded_tools_node(state: State):
    """Execute pending tool calls only if approval binding still matches."""

    last_message = state["messages"][-1]
    tool_calls = list(getattr(last_message, "tool_calls", []) or [])

    if not tool_calls:
        return {}

    approval_status = state.get("approval_status", "")
    binding = state.get("approval_binding")

    if approval_status not in {"approved", "not_required"}:
        return {
            "messages": _blocked_tool_messages(
                tool_calls,
                "Blocked: tools cannot run without a current approval decision.",
            ),
            "approval_status": "",
            "approval_binding": {},
        }

    if len(tool_calls) > MAX_TOOL_CALLS_PER_BATCH:
        return {
            "messages": _blocked_tool_messages(
                tool_calls,
                "Blocked: tool batch exceeds the maximum allowed size.",
            ),
            "approval_status": "",
            "approval_binding": {},
        }

    allowed, reason = verify_approval_binding(
        tool_calls, approval_status, binding
    )
    if not allowed:
        logger.warning("Tool execution blocked: %s", reason)
        return {
            "messages": _blocked_tool_messages(
                tool_calls,
                reason or "Blocked: tool call is not approved.",
            ),
            "approval_status": "",
            "approval_binding": {},
        }

    token = current_token()
    tool_messages: list[ToolMessage] = []
    patch_history = list(state.get("patch_history") or [])
    patch_guard_used = False

    for index, call in enumerate(tool_calls):
        if not isinstance(call, dict):
            continue
        call_id = call.get("id")
        name = call.get("name")
        args = call.get("args")

        if (
            not isinstance(call_id, str)
            or not call_id
            or not isinstance(name, str)
            or not isinstance(args, dict)
        ):
            blocked = "Blocked: malformed tool call."
            if isinstance(call_id, str) and call_id:
                tool_messages.append(
                    ToolMessage(
                        content=blocked,
                        tool_call_id=call_id,
                        name=str(name or "unknown"),
                    )
                )
            continue

        if token is not None and token.is_cancelled():
            for remaining in tool_calls[index:]:
                if not isinstance(remaining, dict):
                    continue
                remaining_id = remaining.get("id")
                if isinstance(remaining_id, str) and remaining_id:
                    tool_messages.append(
                        ToolMessage(
                            content="Execution blocked: Operation cancelled.",
                            tool_call_id=remaining_id,
                            name=str(remaining.get("name", "unknown")),
                        )
                    )
            break

        tool = _TOOL_MAP.get(name)
        if tool is None:
            tool_messages.append(
                ToolMessage(
                    content=f"Blocked: unknown tool '{name}'.",
                    tool_call_id=call_id,
                    name=name,
                )
            )
            continue

        # A Fixer proposal is bound to the file hash it was generated from.
        if name == "apply_patch" and state.get("patch_base_hash"):
            base_problem = _verify_patch_base(state, args.get("file_path"))
            patch_guard_used = True
            if base_problem:
                logger.warning(base_problem)
                tool_messages.append(
                    ToolMessage(
                        content=base_problem,
                        tool_call_id=call_id,
                        name=name,
                    )
                )
                continue

        try:
            result = tool.invoke(dict(args))
            content = result if isinstance(result, str) else str(result)
        except Exception as exc:
            safe_error = redact_sensitive_text(
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning("Tool '%s' failed: %s", name, safe_error)
            content = f"Error: {safe_error}"

        _record_patch_history(
            state, patch_history, name, args, content, call_id
        )
        tool_messages.append(
            ToolMessage(
                content=content,
                tool_call_id=call_id,
                name=name,
            )
        )

    update: dict[str, Any] = {
        "messages": tool_messages,
        # Consume the approval so the same approval cannot be replayed.
        "approval_status": "",
        "approval_binding": {},
    }
    if patch_guard_used:
        update["patch_base_hash"] = ""
        update["patch_base_hash_file"] = ""
    if patch_history:
        update["patch_history"] = patch_history
    return update


def trailing_tool_batch(messages) -> list[ToolMessage]:
    """Return the consecutive ToolMessages at the end of the history."""

    batch = []

    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            batch.append(message)
        else:
            break

    batch.reverse()

    return batch


def route_after_tools(
    state: State
) -> Literal["fixer", "executor"]:

    if state.get("fix_attempts", 0) >= MAX_FIX_ATTEMPTS:
        return "executor"

    if state.get("executor_steps", 0) >= MAX_EXECUTOR_STEPS:
        return "executor"

    for message in trailing_tool_batch(state["messages"]):
        if (
            message.name in _REPAIRABLE_TOOL_NAMES
            and is_repairable_failure(str(message.content))
        ):
            return "fixer"

    return "executor"


def route_after_executor(
    state: State
) -> Literal["approval", "reviewer"]:

    last_message = state["messages"][-1]

    if getattr(last_message, "tool_calls", None):
        return "approval"

    return "reviewer"


def route_after_approval(
    state: State
) -> Literal["tools", "end"]:

    last_message = state["messages"][-1]

    if (
        state.get("approval_status") in {"approved", "not_required"}
        and getattr(last_message, "tool_calls", None)
    ):
        return "tools"

    return "end"


def route_after_reviewer(
    state: State
) -> Literal["executor", "end"]:

    if state.get("task_complete", False):
        return "end"

    if state.get("review_count", 0) < MAX_REVIEW_ATTEMPTS:
        return "executor"

    return "end"


def create_chat_graph(checkpointer):

    graph_builder = StateGraph(State)

    # Register agents and graph nodes.
    graph_builder.add_node("planner", planner_node)
    graph_builder.add_node("executor", coder_node)
    graph_builder.add_node("approval", approval_node)
    graph_builder.add_node("tools", guarded_tools_node)
    graph_builder.add_node("fixer", fixer_node)
    graph_builder.add_node("reviewer", reviewer_node)

    # Start with planning.
    graph_builder.add_edge(START, "planner")

    graph_builder.add_edge("planner", "executor")

    # Executor -> Approval Gate or Reviewer.
    graph_builder.add_conditional_edges(
        "executor",
        route_after_executor,
        {
            "approval": "approval",
            "reviewer": "reviewer"
        }
    )

    # Approval -> Guarded Tools or END.
    graph_builder.add_conditional_edges(
        "approval",
        route_after_approval,
        {
            "tools": "tools",
            "end": END
        }
    )

    # Fixer patches go through the same approval gate.
    graph_builder.add_edge("fixer", "approval")

    # Tools return to Fixer on failed runs, otherwise to Executor.
    graph_builder.add_conditional_edges(
        "tools",
        route_after_tools,
        {
            "fixer": "fixer",
            "executor": "executor"
        }
    )

    # Reviewer -> Executor or END.
    graph_builder.add_conditional_edges(
        "reviewer",
        route_after_reviewer,
        {
            "executor": "executor",
            "end": END
        }
    )

    return graph_builder.compile(
        checkpointer=checkpointer
    )
