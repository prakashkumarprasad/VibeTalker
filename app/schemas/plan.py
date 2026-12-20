
from pydantic import BaseModel, Field
from typing import Literal


class PlanStep(BaseModel):
    description: str = Field(
        description="A clear action that needs to be performed."
    )

    tool: Literal[
        "list_files",
        "read_file",
        "search_code",
        "write_file",
        "apply_patch",
        "run_command",
        "none"
    ] = Field(
        description="The most appropriate tool for this step."
    )


class TaskPlan(BaseModel):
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
        description="Whether tools are necessary to complete the task."
    )

    steps: list[PlanStep] = Field(
        default_factory=list,
        description="Ordered steps to accomplish the task. Maximum 8 steps."
    )

    safety_notes: list[str] = Field(
        default_factory=list,
        description="Potential risks or permissions that should be considered."
    )
