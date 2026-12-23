APPROVAL_REQUIRED_TOOLS = {
    "apply_patch",
    "run_python_file",
    "compile_and_run",
    "run_pytest",
}


def requires_human_approval(tool_name: str) -> bool:
    """
    Determine whether a tool requires human approval.

    Approval decisions are enforced by Python,
    independently of the LLM.
    """
    return tool_name in APPROVAL_REQUIRED_TOOLS