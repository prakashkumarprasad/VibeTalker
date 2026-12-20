from typing import Any, Literal

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode
from langgraph.types import interrupt

from .state import State
from .nodes import planner_node, coder_node, reviewer_node
from ..tools import TOOLS
from ..guardrails.approval import requires_human_approval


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

    print(
        "\n[VibeTalker] Checking tool approval requirements...",
        flush=True
    )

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

    print(
        "[VibeTalker] Human approval required.",
        flush=True
    )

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

        print(
            "[VibeTalker] Human approved the operation.",
            flush=True
        )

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

    print(
        "[VibeTalker] Operation rejected. Nothing was executed.",
        flush=True
    )

    return {
        "approval_status": "rejected",
        "messages": rejection_messages
    }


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

    if state.get("approval_status") in {
        "approved",
        "not_required"
    }:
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

    # Tools return to Executor.
    graph_builder.add_edge("tools", "executor")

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