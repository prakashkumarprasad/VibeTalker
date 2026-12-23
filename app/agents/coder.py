
import json
import logging

from langchain_core.messages import SystemMessage

from ..guardrails.prompt_injection import (
    untrusted_context_message,
    mark_tool_messages_untrusted,
)

from ..llm import llm
from ..tools import TOOLS
from ..prompts.system import SYSTEM_PROMPT


logger = logging.getLogger(__name__)

coder_llm = llm.bind_tools(TOOLS)


def coder_node(state):

    logger.info("Executor working...")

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
    - Use compile_and_run to execute the file (supports input_text).
    - Use run_pytest for automated tests.

    For Java, JavaScript, TypeScript, C and C++:
    - Use the registered file tools to create or modify source files.
    - Use compile_and_run to compile and execute the file.
    - Inspect COMPILE_RESULT, RUN_RESULT and terminal output.
    - If compilation or execution fails, the Fixer proposes a
      patch. After the patch is applied, re-run compile_and_run
      to verify the fix.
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

    verify_file = state.get("verify_file")

    if verify_file:
        messages.append(
            SystemMessage(
                content=(
                    f"FIX VERIFICATION: '{verify_file}' was just patched "
                    "by the Fixer. Re-run compile_and_run on that file now "
                    "to verify the fix."
                )
            )
        )

    messages.extend(
        mark_tool_messages_untrusted(state["messages"])
    )

    response = coder_llm.invoke(messages)

    logger.info("Executor response received; tool calls: %s", response.tool_calls)

    update = {
        "messages": [response]
    }

    if any(
        call.get("name") == "compile_and_run"
        for call in getattr(response, "tool_calls", []) or []
    ):
        update["verify_file"] = ""

    return update
