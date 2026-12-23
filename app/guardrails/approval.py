"""Human approval policy and execution-time binding helpers."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

APPROVAL_REQUIRED_TOOLS = {
    "apply_patch",
    "rollback_patch",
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


def canonical_args_hash(args: Any) -> str:
    """Return a stable hash for tool arguments.

    The hash binds an approval decision to the exact arguments that were
    displayed to the user, independent of dict key ordering.
    """

    if not isinstance(args, dict):
        args = {"__invalid__": args}
    serialized = json.dumps(
        args,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def normalize_tool_calls(tool_calls: Iterable[dict]) -> list[dict]:
    """Extract the identity/name/args-hash binding for a tool-call batch."""

    calls: list[dict] = []
    for call in tool_calls or []:
        if not isinstance(call, dict):
            raise ValueError("Invalid tool call entry.")
        call_id = call.get("id")
        name = call.get("name")
        args = call.get("args", {})
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("A tool call is missing its ID.")
        if not isinstance(name, str) or not name:
            raise ValueError("A tool call is missing its name.")
        if not isinstance(args, dict):
            raise ValueError("Tool call arguments must be an object.")
        calls.append(
            {
                "id": call_id,
                "name": name,
                "args_hash": canonical_args_hash(args),
            }
        )
    return calls


def batch_hash(calls: Iterable[dict]) -> str:
    """Hash an ordered normalized call list."""

    payload = json.dumps(
        [
            {
                "id": call["id"],
                "name": call["name"],
                "args_hash": call["args_hash"],
            }
            for call in calls
        ],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_approval_binding(tool_calls: Iterable[dict]) -> dict:
    """Create the binding stored in state when approval is requested."""

    calls = normalize_tool_calls(tool_calls)
    return {
        "calls": calls,
        "batch_hash": batch_hash(calls),
    }


def verify_approval_binding(
    tool_calls: Iterable[dict],
    approval_status: str,
    binding: Any,
) -> tuple[bool, str]:
    """Verify pending calls exactly match the approvals recorded in state."""

    try:
        current_calls = normalize_tool_calls(tool_calls)
    except ValueError as exc:
        return False, str(exc)

    sensitive = any(
        requires_human_approval(call["name"]) for call in current_calls
    )

    if not sensitive:
        return True, ""

    if approval_status != "approved":
        return False, (
            "Blocked: sensitive tool call execution requires human approval."
        )

    if not isinstance(binding, dict):
        return False, "Blocked: approval binding is missing."

    approved_calls = binding.get("calls")
    if not isinstance(approved_calls, list):
        return False, "Blocked: approval binding is malformed."

    if batch_hash(current_calls) != binding.get("batch_hash"):
        return False, (
            "Blocked: pending tool calls do not match the approved batch."
        )

    if approved_calls != current_calls:
        return False, (
            "Blocked: tool call IDs or arguments changed after approval."
        )

    return True, ""
