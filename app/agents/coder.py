
import json

from langchain_core.messages import SystemMessage

from ..llm import llm
from ..tools import TOOLS
from ..prompts.system import SYSTEM_PROMPT


coder_llm = llm.bind_tools(TOOLS)


def coder_node(state):

    print("\n[VibeTalker] Executor working...", flush=True)

    messages = [SYSTEM_PROMPT]

    plan = state.get("task_plan")

    if plan:
        messages.append(
            SystemMessage(
                content=(
                    "Follow this execution plan:\n"
                    + json.dumps(plan, indent=2)
                )
            )
        )

    feedback = state.get("review_feedback")

    if feedback:
        messages.append(
            SystemMessage(
                content=(
                    "The Reviewer found incomplete work. "
                    "Fix the following issues:\n" + feedback
                )
            )
        )

    messages.extend(state["messages"])

    response = coder_llm.invoke(messages)

    print("[VibeTalker] Executor response received!", flush=True)
    print("Tool calls:", response.tool_calls, flush=True)

    return {
        "messages": [response]
    }
