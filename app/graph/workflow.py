
from langgraph.graph import StateGraph, START
from langgraph.prebuilt import ToolNode, tools_condition

from .state import State
from .nodes import chatbot
from ..agents.planner import planner_node
from ..tools import TOOLS


def create_chat_graph(checkpointer):

    graph_builder = StateGraph(State)

    # Register nodes
    graph_builder.add_node("planner", planner_node)
    graph_builder.add_node("chatbot", chatbot)
    graph_builder.add_node("tools", ToolNode(tools=TOOLS))

    # Start with planning
    graph_builder.add_edge(START, "planner")

    # Send the plan to the coding agent
    graph_builder.add_edge("planner", "chatbot")

    # Decide whether tools are needed
    graph_builder.add_conditional_edges(
        "chatbot",
        tools_condition
    )

    # After executing tools, return to the coding agent
    graph_builder.add_edge("tools", "chatbot")

    return graph_builder.compile(
        checkpointer=checkpointer
    )
