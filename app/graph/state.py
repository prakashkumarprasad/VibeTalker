
from typing import Annotated
from typing_extensions import TypedDict
from langgraph.graph.message import add_messages


class State(TypedDict, total=False):
    messages: Annotated[list, add_messages]

    task_plan: dict
    task_start_index: int

    review_feedback: str
    review_count: int

    task_complete: bool
    final_review: str

    approval_status: str

    fix_attempts: int
    verify_file: str
