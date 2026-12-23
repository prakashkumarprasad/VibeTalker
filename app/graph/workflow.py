import logging
from typing import Any, Literal

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode
from langgraph.types import interrupt

from .state import State
from ..agents.planner import planner_node
from ..agents.coder import coder_node
from ..agents.reviewer import reviewer_node
from ..agents.fixer import fixer_node, MAX_FIX_ATTEMPTS
from ..tools import TOOLS
from ..guardrails.approval import requires_human_approval
from ..guardrails.terminal_output import is_repairable_failure


logger = logging.getLogger(__name__)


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


def approval_node(state: State):

    logger.info("Checking tool approval requirements...")

    last_message = state["messages"][-1]

    tool_calls = list(
        getattr(last_message, "tool_calls", []) or []
    )

    if not tool_calls:
        return {
            "approval_status": "not_required"
        }

    sensitive_calls = [
        call
        for call in tool_calls
        if requires_human_approval(call.get("name", ""))
    ]

    # No sensitive operations: continue automatically.
    if not sensitive_calls:
        return {
            "approval_status": "not_required"
        }

    # Validate tool call IDs before pausing.
    if any(not call.get("id") for call in tool_calls):
        raise ValueError(
            "Cannot process approval: a tool call is missing its ID."
        )

    actions = []

    for call in tool_calls:

        tool_name = call.get("name", "unknown")

        actions.append({
            "tool": tool_name,
            "requires_approval": requires_human_approval(tool_name),
            "arguments": preview_value(
                call.get("args", {})
            )
        })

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
        )
    })

    # Only an explicit approval allows execution.
    approved = (
        isinstance(decision, dict)
        and decision.get("decision") == "approve"
    )

    if approved:

        logger.info("Human approved the operation.")

        return {
            "approval_status": "approved"
        }

    # Reject the complete batch.
    # ToolMessage objects satisfy the pending tool-call IDs.
    rejection_messages = []

    for call in tool_calls:

        rejection_messages.append(
            ToolMessage(
                content=(
                    "The user rejected this operation. "
                    "The tool was NOT executed."
                ),
                tool_call_id=call["id"],
                name=call.get("name", "unknown")
            )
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
        "messages": rejection_messages
    }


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

    for message in trailing_tool_batch(state["messages"]):
        if (
            message.name == "compile_and_run"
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

    if state.get("review_count", 0) < 2:
        return "executor"

    return "end"


def create_chat_graph(checkpointer):

    graph_builder = StateGraph(State)

    # Register agents and graph nodes.
    graph_builder.add_node("planner", planner_node)
    graph_builder.add_node("executor", coder_node)
    graph_builder.add_node("approval", approval_node)
    graph_builder.add_node("tools", ToolNode(tools=TOOLS))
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

    # Approval -> ToolNode or END.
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