from .state import State
from ..llm import llm_with_tools
from ..prompts.system import SYSTEM_PROMPT


def chatbot(state: State):
    messages = [SYSTEM_PROMPT] + state["messages"]

    print("\n[VibeTalker] Sending request to LLM...", flush=True)

    response = llm_with_tools.invoke(messages)

    print("[VibeTalker] Response received!", flush=True)
    print("Tool calls:", response.tool_calls, flush=True)

    return {"messages": [response]}