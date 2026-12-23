
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(
        description="A clear action that needs to be performed."
    )

    tool: Literal[
        "list_files",
        "read_file",
        "search_code",
        "write_file",
        "apply_patch",
        "rollback_patch",
        "check_python_syntax",
        "run_python_file",
        "compile_and_run",
        "run_pytest",
        "none"
    ] = Field(
        description="The most appropriate tool for this step."
    )


class TaskPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: Literal[
        "general_question",
        "project_exploration",
        "code_generation",
        "code_change",
        "debugging",
        "execution"
    ]

    goal: str = Field(
        description="The user's main objective."
    )

    requires_tools: bool = Field(
        description="Whether tools are necessary."
    )
    
    acceptance_criteria: list[str] = Field(
        description=(
            "Every explicit requirement from the user's request. "
            "Include each requested feature, operation, error case "
            "and testing requirement separately. Never omit any."
        )
    )

    steps: list[PlanStep] = Field(
        max_length=8,
        description="Ordered execution steps. Maximum 8 steps.",
    )

    safety_notes: list[str] = Field(
        description="Potential risks or permissions to consider."
    )
