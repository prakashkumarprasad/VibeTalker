
import json

from ..guardrails.prompt_injection import (
    untrusted_context_message,
    mark_tool_messages_untrusted,
)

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
            untrusted_context_message(
                source="planner_execution_plan",
                content=plan,
            )
        )

    feedback = state.get("review_feedback")

    if feedback:
        messages.append(
            untrusted_context_message(
                source="reviewer_feedback",
                content=feedback,
            )
        )

    messages.extend(
    mark_tool_messages_untrusted(state["messages"])
)

    response = coder_llm.invoke(messages)

    print("[VibeTalker] Executor response received!", flush=True)
    print("Tool calls:", response.tool_calls, flush=True)

    return {
        "messages": [response]
    }
