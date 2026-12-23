"""Executor agent (coder) node with bounded tool loops and error containment."""

import json
import logging

from langchain_core.messages import AIMessage, SystemMessage

from ..guardrails.prompt_injection import (
    untrusted_context_message,
    mark_tool_messages_untrusted,
)
from ..llm import llm
from ..observability.redaction import redact_sensitive_text
from ..tools import TOOLS
from ..prompts.system import SYSTEM_PROMPT


logger = logging.getLogger(__name__)

coder_llm = llm.bind_tools(TOOLS)

MAX_EXECUTOR_STEPS = 12
MAX_TOOL_CALLS_PER_BATCH = 8


def coder_node(state):

    logger.info("Executor working...")

    executor_steps = state.get("executor_steps", 0)

    if executor_steps >= MAX_EXECUTOR_STEPS:
        logger.warning(
            "Executor reached the maximum number of steps (%s).",
            MAX_EXECUTOR_STEPS,
        )
        return {
            "messages": [
                AIMessage(
                    content=(
                        "The Executor reached the maximum number of "
                        "execution steps for this task and stopped to avoid "
                        "an unbounded loop."
                    )
                )
            ],
            "verify_file": "",
            "executor_steps": executor_steps,
        }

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

    try:
        response = coder_llm.invoke(messages)
    except Exception as exc:
        safe_error = redact_sensitive_text(
            f"{type(exc).__name__}: {exc}"
        )
        logger.warning("Executor LLM call failed: %s", safe_error)
        return {
            "messages": [
                AIMessage(
                    content=(
                        "I couldn't complete the request because the "
                        "language model call failed: "
                        f"{safe_error[:300]}"
                    )
                )
            ],
            "executor_steps": executor_steps + 1,
            "verify_file": "",
        }

    # Validate the shape of model-produced tool calls before routing them
    # into the approval gate. Malformed calls are rejected fail-closed.
    tool_calls = list(getattr(response, "tool_calls", []) or [])

    malformed = False
    if len(tool_calls) > MAX_TOOL_CALLS_PER_BATCH:
        malformed = True
    for call in tool_calls:
        if (
            not isinstance(call, dict)
            or not isinstance(call.get("name"), str)
            or not call.get("name")
            or not isinstance(call.get("args"), dict)
            or not isinstance(call.get("id"), str)
            or not call.get("id")
        ):
            malformed = True
            break

    if malformed:
        logger.warning("Executor returned a malformed tool-call batch; blocked.")
        return {
            "messages": [
                AIMessage(
                    content=(
                        "The Executor proposed a malformed or oversized "
                        "tool-call batch, so no tools were executed."
                    )
                )
            ],
            "executor_steps": executor_steps + 1,
            "verify_file": "",
        }

    logger.info("Executor response received; tool calls: %s", tool_calls)

    update = {
        "messages": [response],
        "executor_steps": executor_steps + 1,
    }

    if any(
        call.get("name") in {"compile_and_run", "run_python_file"}
        for call in tool_calls
    ):
        update["verify_file"] = ""

    return update
