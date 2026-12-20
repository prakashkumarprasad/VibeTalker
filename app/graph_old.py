from langgraph.graph import StateGraph, MessagesState, START, END
from typing import Annotated
from typing_extensions import TypedDict
from langgraph.graph.message import add_messages
from langchain_groq import ChatGroq
from dotenv import load_dotenv
from langgraph.prebuilt import ToolNode,tools_condition
from langchain.tools import tool
from langchain_core.messages import SystemMessage
import os
import fnmatch
from pathlib import Path
from langchain.tools import tool

import os

load_dotenv()

WORKSPACE_ROOT = Path(
    os.getenv("VIBETALKER_WORKSPACE", str(Path.cwd()))
).expanduser().resolve()

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".idea",
    ".pytest_cache",
    "dist",
    "build"
}

SENSITIVE_FILES = {
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "secrets.json",
    "id_rsa",
    "id_ed25519"
}

MAX_FILE_SIZE = 1_000_000  # 1 MB


SYSTEM_PROMPT = SystemMessage(content="""
PROJECT EXPLORATION:
- Use list_files to understand project structure.
- Use read_file before modifying existing files.
- Use search_code to locate relevant code.

FILE OPERATIONS:
- Use write_file to create new files.
- Use apply_patch to modify existing files.
- Never overwrite existing files using write_file.
- Prefer small, focused modifications.
- Never modify files without inspecting their existing contents first.
""")

@tool
def read_file(file_path: str):
    """
    Reads an existing file from the workspace.

    Use this tool whenever you need to inspect source code,
    understand an existing implementation, debug errors,
    or prepare to modify an existing file.

    file_path: Relative path of the file to read.
    """

    try:
        path = resolve_workspace_path(file_path)

        if not path.exists() or not path.is_file():
            return "Error: File does not exist."

        if is_sensitive_file(path):
            return "Access denied: This file may contain sensitive information."

        if path.stat().st_size > MAX_FILE_SIZE:
            return "Error: File is too large to read."

        content = path.read_text(encoding="utf-8")

        return content

    except UnicodeDecodeError:
        return "Error: This file is not a supported UTF-8 text file."

    except Exception as e:
        return f"Error reading file: {str(e)}"

@tool
def search_code(query: str, file_pattern: str = "**/*", max_results: int = 30):
    """
    Searches project files for a specific text or code pattern.

    Use this tool to find function definitions, class names,
    variable names, imports, API routes or other code references.

    query: Text to search for.
    file_pattern: File pattern such as *.py, *.js or **/*.java.
    max_results: Maximum matching lines to return.
    """

    try:
        if not query.strip():
            return "Error: Search query cannot be empty."

        max_results = max(1, min(max_results, 100))

        results = []
        query_lower = query.lower()

        files_scanned = 0

        for path in iter_workspace_files(WORKSPACE_ROOT):

            files_scanned += 1

            if files_scanned > 5000:
                break

            relative_path = path.relative_to(WORKSPACE_ROOT).as_posix()

            if not (
                fnmatch.fnmatch(relative_path, file_pattern)
                or fnmatch.fnmatch(path.name, file_pattern)
            ):
                continue

            try:
                if path.stat().st_size > MAX_FILE_SIZE:
                    continue

                content = path.read_text(encoding="utf-8")

            except (UnicodeDecodeError, OSError):
                continue

            for line_number, line in enumerate(content.splitlines(), start=1):

                if query_lower in line.lower():

                    results.append(
                        f"{relative_path}:{line_number}: {line.strip()[:300]}"
                    )

                    if len(results) >= max_results:
                        return "\n".join(results)

        if not results:
            return f"No matches found for '{query}'."

        return "\n".join(results)

    except Exception as e:
        return f"Error searching code: {str(e)}"

@tool
def list_files(directory: str = ".", recursive: bool = True, max_results: int = 200):
    """
    Lists files inside the selected workspace.

    Use this tool to explore project structure, discover source files,
    locate configuration files and understand the existing codebase.

    directory: Directory to explore relative to the workspace.
    recursive: Whether to explore nested directories.
    max_results: Maximum number of files to return.
    """

    try:
        folder = resolve_workspace_path(directory)

        if not folder.exists() or not folder.is_dir():
            return "Error: Directory does not exist."

        max_results = max(1, min(max_results, 500))

        if recursive:
            files = iter_workspace_files(folder)
        else:
            files = (
                path for path in folder.iterdir()
                if path.is_file()
                and not is_sensitive_file(path)
            )

        results = []

        for path in files:
            try:
                path = resolve_workspace_path(str(path))
            except ValueError:
                continue

            if not is_sensitive_file(path):
                results.append(str(path.relative_to(WORKSPACE_ROOT)))

            if len(results) >= max_results:
                break

        if not results:
            return "No files found in this directory."

        return "\n".join(results)

    except Exception as e:
        return f"Error listing files: {str(e)}"

@tool
def apply_patch(file_path: str, old_text: str, new_text: str):
    """
    Modifies an existing file using an exact text replacement.

    Use this tool to fix bugs, modify functions, update imports,
    change existing code or implement features in existing files.

    old_text must match exactly one occurrence in the file.
    If it matches zero or multiple occurrences, the operation is rejected.

    file_path: Existing file to modify.
    old_text: Exact existing code to replace.
    new_text: Replacement code.
    """

    try:
        path = resolve_workspace_path(file_path)

        if not path.exists() or not path.is_file():
            return "Error: File does not exist."

        if is_sensitive_file(path):
            return "Access denied: Cannot modify sensitive files."

        if path.stat().st_size > MAX_FILE_SIZE:
            return "Error: File is too large to modify."

        if not old_text:
            return "Error: old_text cannot be empty."

        content = path.read_text(encoding="utf-8")

        count = content.count(old_text)

        if count == 0:
            return (
                "Patch failed: The specified old_text "
                "was not found in the file."
            )

        if count > 1:
            return (
                f"Patch failed: old_text appears {count} times. "
                "Provide a more specific code block."
            )

        updated_content = content.replace(
            old_text,
            new_text,
            1
        )

        if len(updated_content.encode("utf-8")) > MAX_FILE_SIZE:
            return "Error: Updated file exceeds the 1 MB limit."

        path.write_text(updated_content, encoding="utf-8")

        return (
            f"File successfully modified: "
            f"{path.relative_to(WORKSPACE_ROOT)}"
        )

    except Exception as e:
        return f"Error applying patch: {str(e)}"

@tool
def write_file(file_path: str, content: str):
    """
    Creates a new file inside the selected workspace.

    Use this whenever the user asks to implement a feature,
    generate code, create a module, add a configuration file
    or create another new project file.

    The file must not already exist. Use apply_patch to modify
    existing files instead.

    file_path: New file path relative to the workspace.
    content: Complete file content.
    """

    try:
        path = resolve_workspace_path(file_path)

        if is_sensitive_file(path):
            return "Error: Writing to sensitive files is not allowed."

        if len(content.encode("utf-8")) > MAX_FILE_SIZE:
            return "Error: File content exceeds the 1 MB limit."

        if path.exists():
            return (
                "Error: File already exists. "
                "Read the file first and use apply_patch to modify it."
            )

        path.parent.mkdir(parents=True, exist_ok=True)

        # Exclusive creation prevents accidental overwriting.
        with path.open("x", encoding="utf-8") as file:
            file.write(content)

        return (
            f"File successfully created: "
            f"{path.relative_to(WORKSPACE_ROOT)}"
        )

    except FileExistsError:
        return "Error: File already exists."

    except Exception as e:
        return f"Error creating file: {str(e)}"

@tool()
def run_command(cmd :str):
    """Takes a command line input and executes it on the user's machine and returns the output of the command.
    Example: run_command(cmd="ls") where ls is the command to list the files. """
    result = os.system(command=cmd)
    return result

class State (TypedDict) :
    messages : Annotated[list,add_messages]

def chatbot(state: State):
    messages = [SYSTEM_PROMPT] + state["messages"]
    print("\n[VibeTalker] Sending request to LLM...", flush=True)

    response = llm_with_tools.invoke(messages)

    print("[VibeTalker] Response received!", flush=True)
    print("Tool calls:", response.tool_calls, flush=True)

    return {"messages": [response]}

llm = ChatGroq(
    model="openai/gpt-oss-120b"
)

def resolve_workspace_path(file_path: str):
    """Resolve a path and prevent access outside the workspace."""

    path = Path(file_path).expanduser()

    if not path.is_absolute():
        path = WORKSPACE_ROOT / path

    path = path.resolve()

    try:
        path.relative_to(WORKSPACE_ROOT)
    except ValueError:
        raise ValueError("Access denied: path is outside the workspace.")

    return path


def is_sensitive_file(path: Path):
    """Check whether a file contains potentially sensitive information."""

    return (
        path.name.lower() in SENSITIVE_FILES
        or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}
    )


def iter_workspace_files(directory: Path):
    """Iterate through workspace files while skipping ignored directories."""

    for current, dirs, files in os.walk(directory, followlinks=False):

        dirs[:] = [
            folder for folder in dirs
            if folder not in IGNORED_DIRS
        ]

        for filename in files:
            path = Path(current) / filename

            try:
                path = resolve_workspace_path(str(path))
            except ValueError:
                continue

            if path.is_file() and not is_sensitive_file(path):
                yield path


# llm = ChatOllama(
#     model="qwen3:4b",reasoning=False
# )

# llm = ChatOpenRouter(
#     model="recursive/flint-v1.1:free",
#     temperature=0,
#     timeout=90000,
#     max_retries=0,
#     max_tokens=4096
# )


tools = [
    list_files,
    read_file,
    search_code,
    write_file,
    apply_patch,
    run_command
]

llm_with_tools = llm.bind_tools(tools=tools)

tool_node = ToolNode(tools=tools)
llm_with_tools = llm.bind_tools(tools=tools)

tool_node = ToolNode(tools=tools)

graph_builder = StateGraph(State)

graph_builder.add_node("chatbot",chatbot)
graph_builder.add_node("tools",tool_node)

graph_builder.add_edge(START,"chatbot")
graph_builder.add_conditional_edges(
    "chatbot",
    tools_condition
)
graph_builder.add_edge("tools","chatbot")


def create_chat_graph(checkpointer):
    return graph_builder.compile(checkpointer=checkpointer)

# if __name__ == "__main__":
#     response = llm_with_tools.invoke(
#         [
#             SYSTEM_PROMPT,
#             ("human", "Write Python code for binary search.")
#         ]
#     )

#     print("\nTool calls:")
#     print(response.tool_calls)

#     print("\nResponse:")
#     print(response.content)
