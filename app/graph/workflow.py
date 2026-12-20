
from typing import Literal

from langgraph.graph import StateGraph, START, END
from langgraph.prebuilt import ToolNode

from .state import State
from .nodes import planner_node, coder_node, reviewer_node
from ..tools import TOOLS


def route_after_executor(
    state: State
) -> Literal["tools", "reviewer"]:

    last_message = state["messages"][-1]

    if getattr(last_message, "tool_calls", None):
        return "tools"

    return "reviewer"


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

    graph_builder.add_node("planner", planner_node)
    graph_builder.add_node("executor", coder_node)
    graph_builder.add_node("tools", ToolNode(tools=TOOLS))
    graph_builder.add_node("reviewer", reviewer_node)

    graph_builder.add_edge(START, "planner")

    graph_builder.add_edge("planner", "executor")

    graph_builder.add_conditional_edges(
        "executor",
        route_after_executor,
        {
            "tools": "tools",
            "reviewer": "reviewer"
        }
    )

    graph_builder.add_edge("tools", "executor")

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
