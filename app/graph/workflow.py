from langgraph.graph import StateGraph, START
from langgraph.prebuilt import ToolNode, tools_condition

from .state import State
from .nodes import chatbot
from ..tools import TOOLS


def create_chat_graph(checkpointer):

    graph_builder = StateGraph(State)

    # Register nodes
    graph_builder.add_node("chatbot", chatbot)
    graph_builder.add_node("tools", ToolNode(tools=TOOLS))

    # Starting point
    graph_builder.add_edge(START, "chatbot")

    # Conditional routing
    graph_builder.add_conditional_edges(
        "chatbot",
        tools_condition
    )

    # Return to chatbot after tool execution
    graph_builder.add_edge("tools", "chatbot")

    # Compile graph
    return graph_builder.compile(
        checkpointer=checkpointer
    )