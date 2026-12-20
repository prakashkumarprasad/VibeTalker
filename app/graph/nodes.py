
import json

from langchain_core.messages import SystemMessage

from .state import State
from ..llm import llm_with_tools
from ..prompts.system import SYSTEM_PROMPT
from ..agents.planner import planner_node
from ..agents.coder import coder_node
from ..agents.reviewer import reviewer_node


def chatbot(state: State):

    messages = [SYSTEM_PROMPT]

    plan = state.get("task_plan")

    if plan:
        plan_context = SystemMessage(
            content=(
                "The following is the execution plan created for the "
                "current user request. Follow it while completing the task. "
                "Use the available tools when necessary.\n\n"
                + json.dumps(plan, indent=2)
            )
        )

        messages.append(plan_context)

    messages.extend(state["messages"])

    print("\n[VibeTalker] Coding agent is working...", flush=True)

    response = llm_with_tools.invoke(messages)

    print("\n[VibeTalker] Response received!", flush=True)
    print("Tool calls:", response.tool_calls, flush=True)

    return {
        "messages": [response]
    }
