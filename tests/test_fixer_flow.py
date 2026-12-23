from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
)

from app.agents import fixer as fixer_module
from app.agents import reviewer as reviewer_module
from app.guardrails import path_validator
from app.graph.workflow import route_after_approval, route_after_tools


COMPILE_FAILED = (
    "File: bad.py\n"
    "COMPILE_RESULT: FAILED\n"
    "RUN_RESULT: NOT_RUN\n"
    "Exit code: 1\n"
    "Output:\n\n"
    "Compiler output:\n"
    "bad.py:2: error: invalid syntax"
)

COMPILE_PASSED = (
    "File: bad.py\n"
    "COMPILE_RESULT: PASSED\n"
    "RUN_RESULT: PASSED\n"
    "Exit code: 0\n"
    "Output:\nok"
)


def make_tool_message(content, call_id="call-1", name="compile_and_run"):
    return ToolMessage(
        content=content,
        tool_call_id=call_id,
        name=name,
    )


# -------------------- WORKFLOW ROUTING --------------------

def test_route_to_fixer_from_any_message_in_trailing_batch():
    messages = [
        AIMessage(content=""),
        make_tool_message(COMPILE_FAILED, call_id="compile"),
        make_tool_message("file contents", call_id="read", name="read_file"),
    ]

    assert route_after_tools({
        "messages": messages,
        "fix_attempts": 0,
    }) == "fixer"


def test_route_ignores_blocked_or_non_compile_failures():
    blocked = (
        "File: notes.txt\n"
        "COMPILE_RESULT: FAILED\n"
        "RUN_RESULT: NOT_RUN\n"
        "Exit code: 1\n"
        "Output:\n\n"
        "Errors:\nExecution blocked: Unsupported file type."
    )

    assert route_after_tools({
        "messages": [make_tool_message(blocked)],
        "fix_attempts": 0,
    }) == "executor"

    assert route_after_tools({
        "messages": [
            make_tool_message(
                "Exit code: 1\nOutput:\nError",
                name="run_python_file",
            )
        ],
        "fix_attempts": 0,
    }) == "executor"


def test_route_stops_after_max_fix_attempts():
    assert route_after_tools({
        "messages": [make_tool_message(COMPILE_FAILED)],
        "fix_attempts": fixer_module.MAX_FIX_ATTEMPTS,
    }) == "executor"


def test_route_after_approval_ends_when_no_tool_calls_pending():
    fallback = AIMessage(content="Fixer could not patch the file.")

    assert route_after_approval({
        "messages": [fallback],
        "approval_status": "not_required",
    }) == "end"

    pending = AIMessage(
        content="",
        tool_calls=[{
            "name": "apply_patch",
            "args": {},
            "id": "call-1",
            "type": "tool_call",
        }],
    )

    assert route_after_approval({
        "messages": [pending],
        "approval_status": "approved",
    }) == "tools"


# -------------------- FIXER NODE --------------------

class FakeFixerLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        return self.responses.pop(0)


def make_fix_edit(old_text, new_text, file_path="bad.py"):
    return fixer_module.FixEdit(
        explanation="Fix the reported bug.",
        file_path=file_path,
        old_text=old_text,
        new_text=new_text,
    )


def test_fixer_retries_when_old_text_does_not_match(tmp_path, monkeypatch):
    workspace = tmp_path.resolve()
    (workspace / "bad.py").write_text(
        "def add(a, b):\n    return a - b\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(path_validator, "WORKSPACE_ROOT", workspace)
    monkeypatch.setattr(fixer_module, "WORKSPACE_ROOT", workspace)

    fake_llm = FakeFixerLLM([
        make_fix_edit("return a * b", "return a + b"),
        make_fix_edit("return a - b", "return a + b"),
    ])
    monkeypatch.setattr(fixer_module, "fixer_llm", fake_llm)

    state = {
        "messages": [make_tool_message(
            "File: bad.py\n"
            "COMPILE_RESULT: FAILED\n"
            "RUN_RESULT: NOT_RUN\n"
            "Exit code: 1\n"
            "Output:\n\n"
            "Compiler output:\n"
            "bad.py:2: error: invalid syntax"
        )],
        "fix_attempts": 0,
    }

    result = fixer_module.fixer_node(state)

    assert fake_llm.calls == 2
    assert result["fix_attempts"] == 1
    assert result["verify_file"] == "bad.py"

    tool_call = result["messages"][0].tool_calls[0]
    assert tool_call["name"] == "apply_patch"
    assert tool_call["args"]["old_text"] == "return a - b"
    assert tool_call["args"]["new_text"] == "return a + b"

    # The fixer only proposes a patch; approval and tools apply it.
    assert "return a - b" in (workspace / "bad.py").read_text(encoding="utf-8")


def test_fixer_returns_safe_fallback_when_patch_cannot_be_matched(
    tmp_path,
    monkeypatch,
):
    workspace = tmp_path.resolve()
    (workspace / "bad.py").write_text(
        "value = 1\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(path_validator, "WORKSPACE_ROOT", workspace)
    monkeypatch.setattr(fixer_module, "WORKSPACE_ROOT", workspace)

    fake_llm = FakeFixerLLM([
        make_fix_edit("missing", "value = 2"),
        make_fix_edit("missing", "value = 2"),
    ])
    monkeypatch.setattr(fixer_module, "fixer_llm", fake_llm)

    state = {
        "messages": [make_tool_message(
            "File: bad.py\n"
            "COMPILE_RESULT: FAILED\n"
            "RUN_RESULT: NOT_RUN\n"
            "Exit code: 1\n"
            "Output:\n\n"
            "Compiler output:\n"
            "bad.py:1: error: bad value"
        )],
        "fix_attempts": 0,
    }

    result = fixer_module.fixer_node(state)

    assert result["verify_file"] == ""
    assert result["fix_attempts"] == 1

    message = result["messages"][0]
    assert isinstance(message, AIMessage)
    assert not message.tool_calls
    assert "safe patch" in message.content


def test_fixer_returns_safe_fallback_when_file_is_missing(
    tmp_path,
    monkeypatch,
):
    workspace = tmp_path.resolve()

    monkeypatch.setattr(path_validator, "WORKSPACE_ROOT", workspace)
    monkeypatch.setattr(fixer_module, "WORKSPACE_ROOT", workspace)

    fake_llm = FakeFixerLLM([])
    monkeypatch.setattr(fixer_module, "fixer_llm", fake_llm)

    state = {
        "messages": [make_tool_message(
            "File: missing.py\n"
            "COMPILE_RESULT: FAILED\n"
            "RUN_RESULT: NOT_RUN\n"
            "Exit code: 1\n"
            "Output:\n\n"
            "Errors:\nSyntaxError: invalid syntax"
        )],
        "fix_attempts": 0,
    }

    result = fixer_module.fixer_node(state)

    assert fake_llm.calls == 0
    assert result["verify_file"] == ""
    assert "could not locate" in result["messages"][0].content.lower()


# -------------------- REVIEWER VALIDATION --------------------

def test_reviewer_uses_latest_result_per_tool_and_target():
    messages = [
        HumanMessage(content="Create calc.py"),
        AIMessage(
            content="",
            tool_calls=[{
                "name": "apply_patch",
                "args": {"file_path": "calc.py"},
                "id": "patch-1",
                "type": "tool_call",
            }],
        ),
        ToolMessage(
            content="Patch failed: old_text not found",
            tool_call_id="patch-1",
            name="apply_patch",
        ),
        AIMessage(
            content="",
            tool_calls=[{
                "name": "apply_patch",
                "args": {"file_path": "calc.py"},
                "id": "patch-2",
                "type": "tool_call",
            }],
        ),
        ToolMessage(
            content="File successfully modified: calc.py",
            tool_call_id="patch-2",
            name="apply_patch",
        ),
        AIMessage(
            content="",
            tool_calls=[{
                "name": "compile_and_run",
                "args": {"file_path": "calc.py"},
                "id": "run-1",
                "type": "tool_call",
            }],
        ),
        ToolMessage(
            content=COMPILE_FAILED.replace("bad.py", "calc.py"),
            tool_call_id="run-1",
            name="compile_and_run",
        ),
        AIMessage(
            content="",
            tool_calls=[{
                "name": "compile_and_run",
                "args": {"file_path": "calc.py"},
                "id": "run-2",
                "type": "tool_call",
            }],
        ),
        ToolMessage(
            content=COMPILE_PASSED.replace("bad.py", "calc.py"),
            tool_call_id="run-2",
            name="compile_and_run",
        ),
    ]

    state = {
        "messages": messages,
        "task_start_index": 0,
        "task_plan": {
            "steps": [
                {"description": "Patch file", "tool": "apply_patch"},
                {"description": "Run file", "tool": "compile_and_run"},
            ]
        },
    }

    assert reviewer_module.validate_execution(state) == []


def test_reviewer_rejects_when_latest_compile_result_fails():
    messages = [
        HumanMessage(content="Create calc.py"),
        AIMessage(
            content="",
            tool_calls=[{
                "name": "compile_and_run",
                "args": {"file_path": "calc.py"},
                "id": "run-1",
                "type": "tool_call",
            }],
        ),
        ToolMessage(
            content=COMPILE_FAILED.replace("bad.py", "calc.py"),
            tool_call_id="run-1",
            name="compile_and_run",
        ),
    ]

    state = {
        "messages": messages,
        "task_start_index": 0,
        "task_plan": {
            "steps": [
                {"description": "Run file", "tool": "compile_and_run"},
            ]
        },
    }

    issues = reviewer_module.validate_execution(state)

    assert any("Compilation or program execution" in issue for issue in issues)
