
import json
from langchain_core.messages import SystemMessage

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
    messages.append(
        SystemMessage(
            content="""
    EXECUTOR INSTRUCTIONS:

    Use only the tools provided in your available tool list.

    Select the exact registered tool name and provide arguments
    matching its tool schema.

    For source-code creation and modification:
    - Use the registered file tools.
    - Inspect existing files before modifying them.
    - Verify tool results before reporting success.

    For Python validation:
    - Use check_python_syntax.
    - Use run_python_file when appropriate.
    - Use run_pytest for automated tests.

    For Java and other non-Python languages:
    - Use the registered file tools to create or modify source files.
    - Do not attempt program execution when a compatible
    execution tool is unavailable.
    - Clearly report when compilation or execution has not
    been verified.

    Only perform actions necessary for the user's request.
    PROJECT EXPLORATION:

- When project exploration is necessary, use list_files,
  read_file and search_code.
- Before creating a file, check whether the target file
  already exists.
- If the target file exists, inspect it and use apply_patch
  for modifications.
- After creating or modifying a file, inspect the result
  when necessary using read_file.

TOOL AVAILABILITY:

- If the required operation cannot be performed by an
  available tool, stop and explain the limitation.
- Never substitute an unavailable operation with an
  assumed tool.
- Never generate a tool request unless that exact tool
  exists in the current available tool list.
    """
        )
    )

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
