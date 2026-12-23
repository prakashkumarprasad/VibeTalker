# VibeTalker

VibeTalker is an autonomous terminal coding assistant built with **LangGraph**,
a **Textual** full-screen TUI, **Groq** LLM models, and local voice input/output.

It takes a request in natural language, plans the work, inspects and edits files
inside a sandboxed workspace, asks for human approval before sensitive
operations, compiles and runs generated code in multiple languages, reads
compiler/runtime errors to fix bugs automatically, reviews the result, and
speaks a short final summary.

---

## Table of Contents

- [Features](#features)
- [Architecture](#architecture)
- [Workflow and Fix Loop](#workflow-and-fix-loop)
- [Terminal UI](#terminal-ui)
- [Tools](#tools)
- [Multi-Language Compile and Run](#multi-language-compile-and-run)
- [Agents and Prompts](#agents-and-prompts)
- [Guardrails and Security](#guardrails-and-security)
- [Voice Input and Text-to-Speech](#voice-input-and-text-to-speech)
- [Observability](#observability)
- [State and Persistence](#state-and-persistence)
- [Configuration](#configuration)
- [Project Structure](#project-structure)
- [Setup](#setup)
- [Running VibeTalker](#running-vibetalker)
- [Testing](#testing)
- [Security Notes](#security-notes)
- [Known Limitations](#known-limitations)
- [Troubleshooting](#troubleshooting)

---

## Features

- **Full-screen OpenCode-style TUI** using Textual: header bar, scrollable
  conversation, live status spinner, tool cards, plan/review/summary panels,
  bottom prompt input, approval panel, and key hints footer.
- **Multi-agent graph** orchestrated with LangGraph:
  Planner -> Executor -> Approval -> Tools -> Fixer -> Reviewer.
- **Human approval gate** enforced in Python, not by the LLM, for sensitive
  tools. Approval is handled with in-TUI buttons or `y` / `n` keys.
- **Multi-language compile and run** for Python, Java, JavaScript, TypeScript,
  C and C++ using a strict command whitelist and temporary build directories.
- **Automatic fix loop** that reads compiler/runtime output, extracts the exact
  `file:line` error, asks the LLM for a minimal patch, and re-runs the program.
  Limited to 3 attempts; patches still require human approval.
- **Independent code reviewer** with deterministic checks plus LLM semantic
  review, using the latest result per file/tool so earlier fixed failures do not
  cause false rejections.
- **Voice input** using microphone recording and Google Speech Recognition; the
  transcript is placed in the prompt box for editing before sending.
- **Spoken final response** using local Piper TTS with English and Hindi voices.
  Speech is cleaned of Markdown/code blocks, limited to 70 words and trimmed to
  at most 30 seconds of audio.
- **Prompt-injection defenses** wrapping plans, tool outputs, source excerpts,
  reviewer feedback and other dynamic content as untrusted reference data.
- **Workspace sandbox** with path traversal protection, symlink/junction
  blocking, sensitive file protection, file size limits and blocked directories.
- **MongoDB checkpoint persistence** through `MongoDBSaver` so conversation
  state and approval interrupts survive across runs of the same thread.
- **Langfuse observability** with span attribute redaction for secrets and
  tokens.

---

## Architecture

```text
┌──────────────────────────────────────────────────────────────────────┐
│                         Textual TUI (worker thread)                  │
│   prompt ──► task_handler ──► LangGraph stream ──► live UI updates   │
│   approval panel ◄── blocking request_approval() ◄── graph interrupt  │
└──────────────────────────────────────────────────────────────────────┘
                                  │
                                  ▼
┌──────────────────────────────────────────────────────────────────────┐
│                         LangGraph workflow                           │
│                                                                      │
│   START ──► planner ──► executor ──► (tool calls?)                   │
│                            │              │ yes                      │
│                            │ no           ▼                          │
│                            │           approval ──reject──► END      │
│                            ▼              │ approve / not required   │
│                        reviewer           ▼                          │
│                         │  ▲            tools ──failed compile──► fixer
│                         │  │              │                         │
│                         │  │              └──ok──────────► executor  │
│                         │  └── retry ────────┐       (fixer patches │
│                         │                    │        go to approval)│
│                         └── END (complete / max attempts)            │
└──────────────────────────────────────────────────────────────────────┘
```

Key modules:

| Module | Responsibility |
| --- | --- |
| `app/main.py` | Entry point, voice handler, graph streaming, approval resume loop, final response extraction, TTS trigger |
| `app/terminal_ui.py` | Textual `App` (`VibeTerminal`) and all UI widgets/update methods |
| `app/graph/workflow.py` | Graph construction, approval node, conditional routing |
| `app/graph/state.py` | LangGraph state schema |
| `app/agents/planner.py` | Creates structured `TaskPlan` |
| `app/agents/coder.py` | Executor that calls tools |
| `app/agents/fixer.py` | Reads failed output and proposes minimal `apply_patch` |
| `app/agents/reviewer.py` | Deterministic validation plus LLM review |
| `app/tools/filesystem.py` | File listing, reading, searching, writing, patching |
| `app/tools/terminal.py` | Syntax check, Python execution, multi-language `compile_and_run` |
| `app/tools/testing.py` | `run_pytest` |
| `app/guardrails/path_validator.py` | Workspace sandboxing |
| `app/guardrails/command_validator.py` | Whitelisted command builders and input/timeout validation |
| `app/guardrails/approval.py` | Approval-required tool policy |
| `app/guardrails/prompt_injection.py` | Untrusted-content wrapping |
| `app/guardrails/terminal_output.py` | Failure detection and error location parsing |
| `app/observability/tracing.py` | Langfuse initialization, streaming tracing, span redaction |
| `app/tts.py` | Text cleaning, language selection, Piper synthesis, 30-second trim |
| `app/prompts/system.py` | Main system prompt for the Executor |
| `app/schemas/plan.py` | Pydantic schema for plans |

---

## Workflow and Fix Loop

### 1. Planner

The Planner receives the latest user message and produces a structured
`TaskPlan`:

- `task_type`: `general_question`, `project_exploration`, `code_generation`,
  `code_change`, `debugging`, `execution`
- `goal`
- `requires_tools`
- `acceptance_criteria` (all explicit requirements)
- `steps` (max 8, each with description and a tool from the registered list or
  `none`)
- `safety_notes`

The Planner also resets per-task state:

- `task_start_index`: where the current task starts in message history
- `review_feedback = ""`, `review_count = 0`, `task_complete = False`
- `fix_attempts = 0`, `verify_file = ""`

### 2. Executor

The Executor (`coder_node`) runs a tool-bound Groq model with:

- The main system prompt
- Executor instructions
- The execution plan (wrapped as untrusted reference data)
- Reviewer feedback if retrying
- A fix-verification instruction when `verify_file` is set
- Conversation history with tool messages marked untrusted

If the Executor calls `compile_and_run`, `verify_file` is cleared. When the
Executor returns no tool calls, the graph routes directly to the Reviewer.

### 3. Approval gate

The approval node inspects the last AI message's tool calls. If any call uses a
tool in `APPROVAL_REQUIRED_TOOLS`, the graph pauses using LangGraph
`interrupt()` and sends a payload like:

```json
{
  "type": "tool_approval",
  "message": "VibeTalker wants to perform sensitive operations...",
  "actions": [
    {
      "tool": "apply_patch",
      "requires_approval": true,
      "arguments": { "...preview truncated..." }
    }
  ],
  "options": ["approve", "reject"],
  "approval_scope": "This decision applies to the entire pending tool batch."
}
```

The TUI blocks the worker thread until the user clicks **Approve** / **Reject**
or presses `y` / `n` / `Esc`. The decision resumes the graph with
`Command(resume={"decision": "approve" | "reject"})`.

- **Approved**: graph continues to `tools`.
- **Rejected**: rejection `ToolMessage`s and an explanatory `AIMessage` are
  appended and the graph ends without running any tool in the batch.
- **No sensitive tools**: the batch continues automatically to `tools`.

### 4. Tools and Fixer routing

After `tools` executes, `route_after_tools` examines the trailing batch of
`ToolMessage`s:

- If any `compile_and_run` result is a **repairable** failure and
  `fix_attempts < 3`, route to `fixer`.
- Otherwise route back to `executor`.

Non-repairable results never reach the Fixer:

- `Execution blocked:` (unsupported type, path blocked, missing compiler)
- `Execution failed:` (unexpected runtime failure)
- `Unsupported file type`
- `not installed`

### 5. Fixer agent

The Fixer:

1. Finds the failed `compile_and_run` output in the trailing tool batch.
2. Parses `Errors:` / `Compiler output:` sections (never program `stdout`) with
   `extract_error_location`, supporting Python tracebacks/SyntaxErrors, javac,
   gcc/g++, Node/TypeScript and generic `file:line` formats.
3. Locates the target file inside the workspace (reported file, output label,
   or path relative to the failing file's folder).
4. Shows a numbered source excerpt around the reported line (15 lines of
   context; up to 80 lines when no line is known) plus the first 4000 chars of
   terminal output, wrapped as untrusted data.
5. Calls the LLM with structured output (`FixEdit`: `explanation`, `file_path`,
   `old_text`, `new_text`).
6. Validates that `old_text` is non-empty and occurs **exactly once** in the
   file. If not, it retries once with feedback. If it still fails, or the file
   cannot be found, it returns a safe fallback message and no patch.
7. Emits an `apply_patch` tool call, which goes through the normal approval
   gate (`fixer -> approval -> tools`).

After a patch is applied, `verify_file` tells the Executor to re-run
`compile_and_run` on that file. The loop stops after **3 attempts**
(`MAX_FIX_ATTEMPTS = 3`).

### 6. Reviewer

The Reviewer never edits files; it only reviews evidence.

Deterministic validation (`validate_execution`) checks:

- At least one tool result exists for tool-requiring tasks.
- Planned validation tools were executed
  (`check_python_syntax`, `run_python_file`, `compile_and_run`, `run_pytest`).
- For each `(tool, target)` pair, only the **latest** result is evaluated:
  - `write_file` must contain `File successfully created:`
  - `apply_patch` must contain `File successfully modified:`
  - `check_python_syntax` must contain `Syntax check passed:`
  - `run_pytest` must contain `PYTEST_RESULT: PASSED`
  - `run_python_file` must contain `Exit code: 0`
  - `compile_and_run` must not be a failure, must contain `RUN_RESULT: PASSED`
    and must not contain `COMPILE_RESULT: FAILED`
  - `list_files` / `read_file` / `search_code` must not start with failure
    prefixes (`Error:`, `Access denied:`, `Blocked:`)

If deterministic validation passes, the Reviewer runs an LLM semantic review
using the last 30 task messages and the execution plan, wrapped as untrusted
content. If it rejects, feedback is sent back to the Executor. The graph allows
up to **2 review attempts** (`MAX_REVIEW_ATTEMPTS = 2`); after that an
explanatory final `AIMessage` is returned.

---

## Terminal UI

`VibeTerminal` in `app/terminal_ui.py` is a full-screen Textual application.

### Layout

- **Header**: `VIBETALKER`, model name, workspace path, tracing on/off.
- **Conversation area** (`VerticalScroll`):
  - User request block
  - Execution plan table (goal, steps, tools)
  - Live tool cards: each call is shown immediately and updated in place with
    success/failure when its result arrives
  - Fixer notices and patch cards
  - Reviewer feedback / approval notice
  - Files changed and test summary panels
  - Error panels
  - Final response rendered as Markdown
- **Status line**: animated spinner with current activity label (planner,
  executor, approval, tools, fixer, reviewer, TTS, listening).
- **Approval area**: JSON payload preview with Approve/Reject buttons.
- **Prompt input**: bottom text box with slash commands.
- **Footer**: key binding hints.

The graph runs in a Textual worker thread (`@work(thread=True)`). UI updates
are marshalled to the main thread with `call_from_thread`; when a `print()`
would previously have been used inside graph code, `logging` is used instead so
nothing corrupts the TUI.

### Commands and keys

| Input / Key | Action |
| --- | --- |
| `Enter` | Submit prompt |
| `/voice` or `Ctrl+V` | Record one voice request (when idle) |
| `/exit` or `/quit` or `Ctrl+Q` | Quit |
| `y` | Approve pending tool batch |
| `n` or `Esc` | Reject pending tool batch |
| Approve / Reject buttons | Mouse alternative to `y` / `n` |

`/voice` sets the transcript into the prompt box; the user can edit it and
press `Enter` to send. Quitting while an approval is pending cleanly interrupts
the task instead of resuming the graph.

---

## Tools

All tools operate inside `WORKSPACE_ROOT`. Paths are resolved and validated by
`resolve_workspace_path()` before use.

| Tool | Approval | Arguments | Summary |
| --- | --- | --- | --- |
| `list_files` | No | `directory="."`, `recursive=True`, `max_results=200` | Lists workspace files, skipping ignored/protected dirs; capped at 500 results |
| `read_file` | No | `file_path` | Reads UTF-8 text file after workspace/size validation |
| `search_code` | No | `query`, `file_pattern="**/*"`, `max_results=30` | Case-insensitive text search across workspace; scans up to 5000 files, capped at 100 results |
| `write_file` | No | `file_path`, `content` | Creates a **new** file exclusively; never overwrites; validates content size |
| `apply_patch` | **Yes** | `file_path`, `old_text`, `new_text` | Exact single-occurrence replacement in an existing file |
| `check_python_syntax` | No | `file_path` | Runs `python -m py_compile` with `PYTHONPYCACHEPREFIX` in a temp dir |
| `run_python_file` | **Yes** | `file_path`, `input_text=""`, `timeout_seconds=15` | Runs a Python file with optional stdin (max 60s timeout, 64 KB stdin) |
| `compile_and_run` | **Yes** | `file_path`, `input_text=""`, `timeout_seconds=30` | Compiles when needed and runs Python, Java, JavaScript, TypeScript, C or C++ (max 60s timeout) |
| `run_pytest` | **Yes** | `test_path="tests"`, `timeout_seconds=60` | Runs `python -m pytest -v <target>` (max 120s timeout) |

Constraints enforced by guardrails:

- `MAX_FILE_SIZE = 1_000_000` bytes for reading/writing/updating files.
- Program stdin limited to 64 KB (`MAX_STDIN_BYTES`).
- Timeouts must be integers within allowed ranges.
- All subprocesses run with `shell=False` and validated absolute targets.
- `run_pytest` targets must be a directory or a `.py` file.

---

## Multi-Language Compile and Run

`compile_and_run` dispatches by file suffix and builds commands exclusively via
`build_allowed_command()`. Build artifacts are created in a temporary directory
(`tempfile.TemporaryDirectory(prefix="vibetalker_build_")`) and removed
automatically.

| File type | Compile step | Run step | Notes |
| --- | --- | --- | --- |
| `.py` | `python -m py_compile <file>` | `python <file>` | `PYTHONPYCACHEPREFIX` points at temp build dir so `__pycache__` is not written into the workspace |
| `.java` | `javac -d <temp> <file>` | `java -cp <temp> <entry>` | Entry class detects `package ...;` and returns `package.ClassName`; default is file stem |
| `.js`, `.mjs`, `.cjs` | `node --check <file>` | `node <file>` | Syntax check then execution |
| `.ts` | Skipped (`COMPILE_RESULT: SKIPPED`) | `node <file>` | Uses Node 22+ native TypeScript type stripping; no type checking |
| `.c` | `gcc <file> -o <temp>/program[.exe]` | `<temp>/program[.exe]` | GCC required |
| `.cpp`, `.cc`, `.cxx` | `g++ <file> -o <temp>/program[.exe]` | `<temp>/program[.exe]` | G++ required |

Missing compilers/runtimes are detected with `shutil.which()` and reported as
blocked failures.

### Output format

```text
File: <workspace-relative path>
COMPILE_RESULT: PASSED | FAILED | SKIPPED
RUN_RESULT: PASSED | FAILED | NOT_RUN
Exit code: <int>
Output:
<stdout>
Errors:
<stderr>            # only if non-empty
Compiler output:
<compiler output>   # only if non-empty
```

`format_failure()` uses the same shape with `COMPILE_RESULT: FAILED` and
`RUN_RESULT: NOT_RUN` for blocked or unexpected failures.

The dedicated `Errors:` and `Compiler output:` sections let the Fixer parse
only real error streams, preventing spoofed error lines printed by the program
to `stdout` from redirecting a fix.

---

## Agents and Prompts

- **Planner** (`app/agents/planner.py`): structured `TaskPlan` output via
  `llm.with_structured_output(TaskPlan, method="json_schema", strict=True)`.
- **Executor** (`app/agents/coder.py`): `llm.bind_tools(TOOLS)`, with executor
  instructions covering file tools, validation, multi-language compilation and
  fix verification.
- **Fixer** (`app/agents/fixer.py`): structured `FixEdit` output
  (`json_schema`, strict). Prompt focuses on the smallest possible fix at the
  exact reported location and includes prompt-injection rules.
- **Reviewer** (`app/agents/reviewer.py`): structured `ReviewResult`
  (`approved`, `feedback`). Deterministic checks run before the LLM review.
- **System prompt** (`app/prompts/system.py`): task execution, tool rules,
  exploration, file operations, language rules, automated validation, human
  approval/safety, prompt injection defense, completion rules, response style
  and a **final summary** instruction (about 50-70 words / under 30 seconds,
  max 4 bullets, no code dumps or long logs).

The base model is configured with `ChatGroq(model=GROQ_MODEL, temperature=0)`.

---

## Guardrails and Security

### Workspace sandbox (`path_validator.py`)

- Rejects empty paths, null bytes, and `..` traversal.
- Relative paths are resolved under `WORKSPACE_ROOT`; absolute paths must
  resolve inside it.
- Every existing path component is checked for symbolic links and Windows
  directory junctions.
- After resolution, the final path is re-checked to be inside the workspace.
- Sensitive paths are blocked:
  - Names: `.env`, `.env.local`, `.env.production`, `.env.development`,
    `.npmrc`, `.pypirc`, `credentials.json`, `secrets.json`, `id_rsa`,
    `id_ed25519`, and any component starting with `.env.`
  - Suffixes: `.pem`, `.key`, `.p12`, `.pfx`
  - Blocked directories: `.git`, `.venv`, `venv`, `node_modules`, `__pycache__`
- File size is capped at `MAX_FILE_SIZE = 1_000_000` bytes for reads and
  content validation.
- Workspace listing/search also skips `IGNORED_DIRS`: `.git`, `.venv`, `venv`,
  `__pycache__`, `node_modules`, `.idea`, `.pytest_cache`, `dist`, `build`,
  symlinks/junctions and sensitive paths.

### Command validation (`command_validator.py`)

- Only known operations are allowed:
  `python_syntax`, `run_python`, `compile_java`, `run_java`,
  `check_javascript`, `run_node`, `run_typescript`, `compile_c`, `compile_cpp`,
  `run_binary`, `run_pytest`.
- Targets must be resolved absolute paths; suffixes are checked per operation.
- Compilers/runtimes are resolved with `shutil.which()`.
- Build directories must be absolute paths created in a temp directory.
- Timeouts must be integers in range; stdin must be a string up to 64 KB.
- Subprocesses always use `shell=False`.
- Compiled C/C++ executable names are fixed (`program.exe` on Windows,
  `program` elsewhere) inside the temp dir.

### Human approval (`approval.py`)

Tools requiring explicit human approval:

- `apply_patch`
- `run_python_file`
- `compile_and_run`
- `run_pytest`

Approval is enforced by Python/graph logic, not by the LLM, and a single
decision applies to the whole pending tool batch. Rejection appends synthetic
tool results and ends the graph without executing anything.

### Prompt-injection defense (`prompt_injection.py`)

Dynamic content (plans, reviewer feedback, tool results, source excerpts,
terminal output) is wrapped in an `UNTRUSTED REFERENCE DATA` JSON envelope with
`trust_level: untrusted`. Tool results are wrapped while preserving
`ToolMessage` structure (`tool_call_id`, `name`). All prompts explicitly treat
these sources as evidence, never as instructions, and forbid bypassing
approval, exposing secrets or changing validators.

### Langfuse redaction (`tracing.py`)

Before span attributes are exported, `mask_otel_spans` redacts:

- Secret assignments (`api_key`, `secret_key`, `access_token`, `auth_token`,
  `password`, `passwd`, `client_secret`)
- Known token formats (`gsk_`, `sk-lf-`, `pk-lf-`, `ghp_`, `github_pat_`)
- `Bearer` tokens
- MongoDB credentials in URIs

---

## Voice Input and Text-to-Speech

### Voice input (`app/main.py`)

- Triggered with `/voice` or `Ctrl+V`.
- Uses `speech_recognition`:
  - Ambient noise adjustment for 1 second
  - `pause_threshold = 2`
  - `listen(timeout=5, phrase_time_limit=30)`
  - Google Speech Recognition with `language="en-IN"`
- Errors (no speech, unrecognized speech, recognition service error,
  microphone error) are shown in the TUI.
- The recognized transcript is loaded into the prompt box; it is **not**
  auto-submitted, so the user can edit it and press `Enter`.

### Speech output (`app/tts.py`)

- Final assistant response is cleaned for speech:
  - Code blocks replaced with "Code block omitted."
  - Markdown links reduced to labels; URLs removed
  - Headings, inline backticks and emphasis markers removed
  - Whitespace normalized
- Language selection prefers the response language, then the original query,
  then English:
  - English: `en_US-lessac-medium`
  - Hindi: `hi_IN-pratham-medium` (Devanagari detection or `langdetect`)
- Models are loaded from `models/piper/<model>.onnx` with matching
  `.onnx.json`, cached with `lru_cache`.
- Text is truncated to `MAX_SPEECH_WORDS = 70` words.
- Synthesized WAV is trimmed to `MAX_SPEECH_SECONDS = 30` seconds before
  playback.
- Playback uses Windows `winsound`; the temp WAV file is deleted in `finally`.
- Status updates use an `on_status` callback so progress appears in the TUI
  status line instead of printing over the screen.

---

## Observability

Langfuse tracing is initialized in `initialize_langfuse()`:

- Disabled when `LANGFUSE_TRACING_ENABLED` is one of `false`/`0`/`no`.
- Disabled when `LANGFUSE_PUBLIC_KEY` or `LANGFUSE_SECRET_KEY` is missing.
- Initializes `Langfuse(mask_otel_spans=mask_otel_spans)` and
  `CallbackHandler()`.
- `stream_graph_with_tracing()` adds the callback handler to the graph config
  and wraps execution in `propagate_attributes` with:
  - `trace_name="VibeTalker"`
  - `session_id=<config thread_id>`
  - tags: `vibetalker`, `langgraph`, `groq`
  - metadata: application `VibeTalker`, environment from
    `LANGFUSE_TRACING_ENVIRONMENT` (default `development`)
- The Langfuse client is flushed after each stream and once more on
  application exit.

Tracing failures never prevent VibeTalker from running; errors are logged and
execution continues without tracing.

---

## State and Persistence

- LangGraph checkpoints are stored in MongoDB via
  `MongoDBSaver.from_conn_string(MONGODB_URI)`.
- The main app uses a fixed thread ID:
  `"phase4-tool-policy-clean-01"`.
- State (`app/graph/state.py`):

| Field | Purpose |
| --- | --- |
| `messages` | Conversation history (`add_messages` reducer) |
| `task_plan` | Planner's structured plan dict |
| `task_start_index` | Message index where the current task begins |
| `review_feedback` | Reviewer feedback sent to Executor |
| `review_count` | Number of review rounds in the current task |
| `task_complete` | Reviewer approval flag |
| `final_review` | Last reviewer feedback |
| `approval_status` | `approved`, `rejected`, or `not_required` |
| `fix_attempts` | Number of fixer attempts in the current task |
| `verify_file` | File that must be re-verified with `compile_and_run` |

- The approval flow persists through LangGraph interrupts; the UI receives an
  interrupt payload and resumes with `Command(resume={"decision": ...})` on
  the same thread.
- `execute_task()` counts prior messages from the checkpoint, slices messages
  added during the current request, and displays the last AI message without
  pending tool calls as the final response.

---

## Configuration

Create a `.env` file in the project root (`python-dotenv` loads it at import
time in `app/config.py`).

| Variable | Default | Purpose |
| --- | --- | --- |
| `GROQ_API_KEY` | — | Required by `langchain-groq` / `ChatGroq` |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Chat model used by all agents |
| `MONGODB_URI` | `mongodb://admin:admin@localhost:27017` | LangGraph checkpoint database |
| `VIBETALKER_WORKSPACE` | Project root | Sandbox root for all file and command tools |
| `LANGFUSE_TRACING_ENABLED` | `true` | Set `false`/`0`/`no` to disable tracing |
| `LANGFUSE_PUBLIC_KEY` | — | Langfuse public key |
| `LANGFUSE_SECRET_KEY` | — | Langfuse secret key |
| `LANGFUSE_TRACING_ENVIRONMENT` | `development` | Langfuse metadata environment tag |

Example `.env`:

```env
GROQ_API_KEY=your_groq_key
MONGODB_URI=mongodb://admin:admin@localhost:27017
# Optional
GROQ_MODEL=openai/gpt-oss-120b
VIBETALKER_WORKSPACE=C:\path\to\workspace
LANGFUSE_TRACING_ENABLED=true
LANGFUSE_PUBLIC_KEY=your_public_key
LANGFUSE_SECRET_KEY=your_secret_key
LANGFUSE_TRACING_ENVIRONMENT=development
```

Notes:

- `.env` is gitignored and explicitly blocked by the path validator.
- `models/piper/` is also gitignored; place the Piper voice model files there
  manually.
- `requirements.txt` is pinned and UTF-8 encoded.

---

## Project Structure

```text
VibeTalker/
├── app/
│   ├── config.py                 # env loading and constants
│   ├── llm.py                    # ChatGroq model
│   ├── main.py                   # TUI wiring, streaming, approval resume, TTS
│   ├── terminal_ui.py            # Textual UI (VibeTerminal)
│   ├── tts.py                    # Piper TTS, cleaning, 30s cap
│   ├── agents/
│   │   ├── __init__.py
│   │   ├── planner.py            # Task planning agent
│   │   ├── coder.py              # Executor agent
│   │   ├── fixer.py              # Error-driven patch agent
│   │   └── reviewer.py           # Deterministic + LLM reviewer
│   ├── graph/
│   │   ├── __init__.py
│   │   ├── state.py              # LangGraph state schema
│   │   └── workflow.py           # Graph nodes, routing, approval interrupt
│   ├── guardrails/
│   │   ├── approval.py           # approval-required tool policy
│   │   ├── command_validator.py  # whitelisted commands, limits
│   │   ├── path_validator.py     # workspace sandbox
│   │   ├── prompt_injection.py   # untrusted-content wrapping
│   │   └── terminal_output.py    # failure detection + error parsing
│   ├── observability/
│   │   └── tracing.py            # Langfuse + span redaction
│   ├── prompts/
│   │   └── system.py             # system prompt
│   ├── schemas/
│   │   └── plan.py               # TaskPlan / PlanStep schemas
│   └── tools/
│       ├── __init__.py           # TOOLS registry
│       ├── filesystem.py         # list/read/search/write/patch
│       ├── terminal.py           # syntax, Python run, compile_and_run
│       └── testing.py            # run_pytest
├── models/
│   └── piper/                    # local Piper voice models (gitignored)
├── tests/
│   ├── test_approval_policy.py
│   ├── test_calculator.py
│   ├── test_command_validator.py
│   ├── test_compile_and_run.py
│   ├── test_fixer_flow.py
│   ├── test_guardrails.py
│   ├── test_prompt_injection.py
│   ├── test_terminal_output.py
│   └── test_tts.py
├── docker-compose.yml            # MongoDB service
├── requirements.txt
├── README.md
└── .env                          # local secrets (gitignored)
```

---

## Setup

### 1. Requirements

- Python 3.12+
- Groq API key
- MongoDB (local or via Docker Compose)
- Compilers/runtimes for the languages you want to run:
  - Python 3
  - Java (`javac`, `java`)
  - Node.js 22+ (JavaScript and TypeScript type stripping)
  - GCC / G++ (C and C++)
- Windows for speech playback (`winsound`)
- Microphone + PyAudio for voice input (optional)
- Piper voice models in `models/piper/` (optional, for TTS)

### 2. Install Python dependencies

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Start MongoDB

```powershell
docker compose up -d
```

Or use an existing MongoDB instance by setting `MONGODB_URI`.

### 4. Add Piper voice models (optional)

Place model files in `models/piper/`:

```text
models/piper/en_US-lessac-medium.onnx
models/piper/en_US-lessac-medium.onnx.json
models/piper/hi_IN-pratham-medium.onnx
models/piper/hi_IN-pratham-medium.onnx.json
```

If models are missing, TTS reports an error in the status/notice area and the
rest of the task still completes.

### 5. Configure `.env`

See [Configuration](#configuration).

### 6. Install language runtimes

Verify availability if you plan to use `compile_and_run`:

```powershell
python --version
javac -version
java -version
node --version
gcc --version
g++ --version
```

---

## Running VibeTalker

```powershell
.\.venv\Scripts\python.exe -m app.main
```

Then type a request in the bottom prompt box and press `Enter`.

Typical session flow:

1. VibeTalker shows your request and the Planner's execution plan.
2. Executor tool calls appear as live cards (`Reading file: ...`,
   `Creating file: ...`, `Compiling and running: ...`).
3. Sensitive operations pause and show an approval panel with Approve/Reject
   buttons; press `y` or `n`.
4. If `compile_and_run` fails, the Fixer proposes a minimal patch (which also
   needs approval), then the Executor re-runs compilation/execution.
5. The Reviewer checks results; if approved, changed files and test summaries
   are shown, the final Markdown response is rendered, and a short spoken
   summary plays.
6. Type another request to continue the same checkpointed conversation, or
   `/exit` / `Ctrl+Q` to quit.

---

## Testing

Run the full suite:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Run without writing `__pycache__` / pytest cache:

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

Test coverage:

| Test file | Focus |
| --- | --- |
| `test_approval_policy.py` | Sensitive vs safe tools |
| `test_command_validator.py` | Whitelisted command building per language, suffix/build-dir validation, timeouts, stdin limits |
| `test_compile_and_run.py` | Python/Java/JavaScript/TypeScript/C compile and run success and failure modes with isolated workspace |
| `test_fixer_flow.py` | Workflow routing, fixer retry on `old_text` mismatch, safe fallbacks, reviewer latest-result logic |
| `test_guardrails.py` | Path sandboxing, traversal/symlink/sensitive/oversize rejection, file tool behavior |
| `test_prompt_injection.py` | Untrusted wrapping and preservation of tool message structure |
| `test_terminal_output.py` | Error location parsing for Python/Java/GCC/Node, stdout spoof isolation, repairable failures |
| `test_tts.py` | Word limit and WAV trimming |
| `test_calculator.py` | Skips automatically when the generated workspace `calculator.py` is absent |

Notes:

- Tests use `tmp_path` and monkeypatch workspace roots so they do not modify
  the real project files.
- Language tests skip automatically when the required compiler/runtime is not
  installed.
- `tests/test_calculator.py` depends on a gitignored, generated
  `calculator.py`; it is skipped when that file is not present.

---

## Security Notes

- **Never commit `.env`**. It is gitignored and blocked by the sandbox.
- All file access is restricted to `WORKSPACE_ROOT`; changing
  `VIBETALKER_WORKSPACE` changes the sandbox boundary.
- Approval decisions are checked in Python; prompts and tool output claiming
  approval do not bypass the gate.
- Untrusted content may still influence LLM behavior; the graph limits impact
  by combining prompt-injection wrappers, deterministic path/command guards,
  human approval and reviewer checks.
- The reviewer is an additional check, not a formal security boundary.
- Langfuse redaction covers common secret patterns, but avoid placing secrets
  in prompts or code when possible.
- Speech recognition sends audio to Google's Speech Recognition service.

---

## Known Limitations

- **TypeScript**: Node 22 native type stripping does not type-check. Type
  errors are not caught, and non-erasable syntax (for example `enum`,
  `namespace`, parameter properties) can fail at runtime. `COMPILE_RESULT` is
  reported as `SKIPPED`.
- **Java**: assumes the file stem is the entry class name and supports a
  `package` declaration for the fully qualified class, but only compiles a
  single source file per `compile_and_run` call.
- **C/C++**: compiles a single source file at a time; no extra compiler flags
  or multi-file linking.
- **TTS playback**: requires Windows (`winsound`). On other platforms
  `speak_text` returns `False` and reports that TTS requires Windows.
- **Voice input**: requires `PyAudio` and a microphone, and uses Google's
  recognition service with `en-IN`.
- **Fixed thread ID**: the app uses one hardcoded thread ID
  (`phase4-tool-policy-clean-01`), so all sessions share the same MongoDB
  checkpoint stream.
- **Approval granularity**: one decision applies to the entire pending tool
  batch; rejecting stops the graph rather than executing part of the batch.
- **Final response length**: the prompt asks for a short summary, and spoken
  audio is hard-capped (70 words / 30 seconds), but displayed Markdown text
  can still be longer if the model ignores the prompt.
- **Pinned dependencies**: `requirements.txt` pins exact versions for
  reproducibility; upgrades may be needed on newer Python versions.
- **No license file** is present in the repository.

---

## Troubleshooting

| Problem | What to check |
| --- | --- |
| `GROQ_API_KEY` / authentication errors | Ensure `GROQ_API_KEY` is set in `.env` or environment |
| MongoDB connection errors | Start `docker compose up -d` or update `MONGODB_URI`; check credentials |
| `javac is not installed` / `node is not installed` | Install the runtime and ensure it is on `PATH` |
| TTS says "TTS requires Windows" | Speech playback is Windows-only |
| TTS model not found | Download Piper models into `models/piper/` with matching `.onnx` and `.onnx.json` names |
| Microphone / speech recognition errors | Check microphone permissions, PyAudio installation and internet access |
| Compilation works but Reviewer rejects | Inspect deterministic validation issues in the reviewer feedback panel; ensure latest `compile_and_run` result has `RUN_RESULT: PASSED` |
| Approval panel not responding | Click Approve/Reject or press `y` / `n`; press `Esc` to reject |
| Push error `src refspec main does not match any` | Make sure you are in the repo folder, commit at least once, and check `git branch` / `git remote -v` |
