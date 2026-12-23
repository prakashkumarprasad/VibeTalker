# VibeTalker

VibeTalker is an autonomous terminal coding assistant built with **LangGraph**,
a **Textual** full-screen TUI, **Groq** LLM models, optional local voice
input/output, and **Docker-isolated** compilation and execution of generated
code.

It takes a request in natural language, plans the work, inspects and edits files
inside a sandboxed workspace, asks for human approval before sensitive
operations, compiles and runs generated code in multiple languages **inside a
hardened Docker container**, reads compiler/runtime errors to fix bugs
automatically, reviews the result, and optionally speaks a short final summary.

Generated code is **never executed on the host**. If Docker or the executor
image is unavailable, execution fails closed with an actionable error.

---

## Table of Contents

- [Features](#features)
- [Architecture](#architecture)
- [Workflow and Fix Loop](#workflow-and-fix-loop)
- [Terminal UI](#terminal-ui)
- [Tools](#tools)
- [Isolated Execution and Languages](#isolated-execution-and-languages)
- [Agents and Prompts](#agents-and-prompts)
- [Guardrails and Security](#guardrails-and-security)
- [Voice Input and Text-to-Speech](#voice-input-and-text-to-speech)
- [Observability and Logging](#observability-and-logging)
- [Sessions, State, and Persistence](#sessions-state-and-persistence)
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
  bottom prompt input, approval panel with diff preview, and key hints footer.
- **Multi-agent LangGraph workflow**:
  Planner -> Executor -> Approval -> Tools -> Fixer -> Reviewer.
- **Human approval gate enforced in Python**, not by the LLM, for sensitive
  tools. Approvals are cryptographically bound to the exact pending tool-call
  batch (call IDs, tool names, and canonical arguments) and consumed once.
- **Docker-only isolated execution** for Python, Java, JavaScript, TypeScript,
  C and C++ with a read-only workspace snapshot, no network, non-root container
  user, dropped capabilities, and CPU/memory/PID/output limits.
- **Secure patch workflow**: `write_file` creates new files exclusively;
  `apply_patch` validates single-occurrence replacement, writes atomically,
  preserves line endings, stores an integrity-checked backup, and returns a
  unified diff. `rollback_patch` refuses to overwrite newer user changes.
- **Automatic fix loop** that reads compiler/runtime output, extracts the exact
  `file:line` error, binds the proposed patch to the failed file's pre-patch
  SHA-256 hash, and asks for approval before applying it. Limited to 3 attempts
  with duplicate-failure and no-op protections.
- **Independent code reviewer** with deterministic checks plus LLM semantic
  review, using nonce-protected execution/test result sections so program
  stdout cannot spoof success.
- **Prompt-injection defenses** wrapping plans, tool outputs, source excerpts,
  reviewer feedback, and other dynamic content as untrusted reference data.
- **Workspace sandbox** with path traversal protection, symlink/junction
  blocking, sensitive file protection, Windows ADS/reserved-name blocking,
  size limits, and blocked directories.
- **Session isolation and persistence** in MongoDB with unique random thread
  IDs, per-thread single-writer locks, user/workspace ownership checks,
  resumable/listable sessions, and configurable checkpoint TTL.
- **Structured observability** with redacting logs, correlation/session
  context, and lazy optional Langfuse tracing with span redaction.
- **Cross-platform voice output** using local Piper TTS and platform playback
  backends (Windows `winsound`, macOS `afplay`, Linux `paplay`/`aplay`/
  `ffplay`/`mpv`). Voice input is optional and loaded lazily.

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
                                  │
                                  ▼
┌──────────────────────────────────────────────────────────────────────┐
│  app/tools/terminal.py + testing.py                                  │
│    ──► ExecutionService                                              │
│          snapshot workspace (excluding secrets/links/heavy dirs)     │
│          ──► DockerBackend: docker run --rm --network none ...       │
│                read-only /workspace, writable /build, user 10001     │
│                cap-drop ALL, no-new-privileges, pids/memory/cpu caps │
└──────────────────────────────────────────────────────────────────────┘
```

Key modules:

| Module | Responsibility |
| --- | --- |
| `app/main.py` | CLI (`--resume`, `--continue-latest`, `--list-sessions`, `--check-config`), voice handler, graph streaming, approval resume loop, task execution, final response extraction, TTS trigger |
| `app/config.py` | Environment loading, runtime/execution settings, validation without secret leakage |
| `app/session.py` | Thread ID validation, per-thread locks, MongoDB client/checkpointer setup, session metadata and ownership checks |
| `app/cancellation.py` | Cooperative cancellation token and context propagation |
| `app/terminal_ui.py` | Textual `App` (`VibeTerminal`) and all UI widgets/update methods |
| `app/graph/workflow.py` | Graph construction, approval node, guarded tool execution, conditional routing |
| `app/graph/state.py` | LangGraph state schema |
| `app/agents/planner.py` | Creates structured `TaskPlan` |
| `app/agents/coder.py` | Executor that calls tools |
| `app/agents/fixer.py` | Reads failure evidence and proposes a minimal `apply_patch` bound to target file + base hash |
| `app/agents/reviewer.py` | Deterministic validation plus LLM review |
| `app/tools/filesystem.py` | Safe listing, reading, searching, exclusive creation, atomic patching, rollback |
| `app/tools/terminal.py` | Syntax check, Python execution, multi-language `compile_and_run` |
| `app/tools/testing.py` | Isolated `run_pytest` |
| `app/execution/service.py` | Workspace snapshot, compile/run orchestration, output formatting, timeouts/cancellation |
| `app/execution/backend.py` | Fail-closed hardened Docker backend, bounded output capture, container cleanup |
| `app/execution/languages.py` | Extensible language runtime registry (Python, Java, JS, TS, C, C++) |
| `app/execution/outputs.py` | Nonce-protected execution/pytest output formatting and trusted parsing |
| `app/execution/snapshot.py` | Safe bounded workspace copying for execution |
| `app/guardrails/approval.py` | Approval-required tool policy, canonical args hash, approval binding/verification |
| `app/guardrails/path_validator.py` | Workspace sandbox and sensitive-path checks |
| `app/guardrails/command_validator.py` | Input/timeout validation |
| `app/guardrails/backup.py` | Secure backup store, integrity checks, atomic writes, expiry cleanup |
| `app/guardrails/prompt_injection.py` | Untrusted-content wrapping |
| `app/guardrails/terminal_output.py` | Failure detection and error location parsing from trusted sections |
| `app/observability/logging.py` | Redacting text/JSON logging with session/correlation context |
| `app/observability/redaction.py` | Shared secret/token/URI redaction |
| `app/observability/tracing.py` | Lazy optional Langfuse initialization, streaming spans, span redaction |
| `app/voice/recognition.py` | Lazy optional microphone speech recognition |
| `app/voice/playback.py` | Cross-platform local audio playback backends |
| `app/tts.py` | Text cleaning, language selection, Piper synthesis, WAV trimming, cancellation/cleanup |
| `app/prompts/system.py` | Main system prompt for the Executor |
| `app/schemas/plan.py` | Pydantic schema for plans |
| `docker/executor/Dockerfile` | Hardened non-root executor image (Python, Node, TypeScript, JDK, GCC/G++, pytest) |
| `docker-compose.yml` | Authenticated MongoDB service with healthcheck |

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

The Planner also resets per-task state including `task_start_index`,
`review_feedback`, `review_count`, `task_complete`, `fix_attempts`,
`verify_file`, `approval_binding`, patch hashes, and fix/patch history. LLM
failures are contained, sanitized, and converted into a safe no-tool plan.

### 2. Executor

The Executor (`coder_node`) runs a tool-bound Groq model with:

- The main system prompt and executor instructions
- The execution plan wrapped as untrusted reference data
- Reviewer feedback if retrying
- A fix-verification instruction when `verify_file` is set
- Conversation history with tool messages marked untrusted

Execution steps and tool-call batch size are bounded. If the Executor calls
`compile_and_run`, `verify_file` is cleared. When the Executor returns no tool
calls, the graph routes directly to the Reviewer.

### 3. Approval gate

The approval node inspects the last AI message's tool calls. If any call uses a
tool in `APPROVAL_REQUIRED_TOOLS`, the graph pauses using LangGraph
`interrupt()` and sends a payload containing the requested operations, previews
(arguments JSON or a unified patch diff), and options.

The TUI blocks the worker thread until the user clicks **Approve** / **Reject**
or presses `y` / `n` / `Esc`. The decision resumes the graph with
`Command(resume={"decision": "approve" | "reject"})`.

- On approval, Python builds an **approval binding** over the pending calls:
  call ID, tool name, and canonical JSON hash of arguments. The guarded tool
  node verifies that the binding matches the current pending calls, executes
  exactly that batch, and consumes the approval.
- Tampered arguments, changed call IDs, replayed checkpoints, malformed calls,
  unknown tools, or oversized batches are blocked without executing tools.
- **Rejected** calls append synthetic rejection `ToolMessage`s and end the
  graph without running any tool in the batch.
- **No sensitive tools**: the batch continues automatically to the tools node.

### 4. Tools and Fixer routing

After tools execute, `route_after_tools` examines the trailing batch of
`ToolMessage`s:

- If any `compile_and_run` result is a **repairable** failure and
  `fix_attempts < 3`, route to `fixer`.
- Otherwise route back to `executor`.

Non-repairable results never reach the Fixer:

- `Execution blocked:` (unsupported type, path blocked, Docker unavailable,
  missing image/runtime)
- `Execution failed:` (unexpected runtime/backend failure)
- Program timeouts
- `Unsupported file type`
- `not installed`
- `could not produce a safe patch`

Timeouts and backend/blocking errors are surfaced as failures but are not
treated as code bugs to patch.

### 5. Fixer agent

The Fixer:

1. Finds the failed `compile_and_run` result in the trailing tool batch.
2. Parses only nonce-protected `Errors:` / `Compiler output:` sections (never
   program `stdout`) using `parse_execution_output` and
   `extract_error_location`. Supports Python tracebacks/SyntaxErrors, javac,
   gcc/g++, Node/TypeScript, and generic `file:line` formats.
3. Locates the target file inside the workspace (reported file, output label,
   or path relative to the failing file's folder).
4. Shows a numbered source excerpt around the reported line plus bounded
   terminal output wrapped as untrusted data.
5. Calls the LLM with structured output (`FixEdit`: `explanation`, `file_path`,
   `old_text`, `new_text`).
6. Validates that:
   - the edit targets the failing file,
   - `old_text` is non-empty and occurs **exactly once**,
   - the patch is not a no-op,
   - the current file hash matches the pre-analysis hash (`patch_base_hash`).
7. Retries once with feedback if validation fails; otherwise returns a safe
   fallback message without a patch. LLM failures are sanitized and redacted.
8. Emits an `apply_patch` tool call, which goes through the normal approval
   gate. The approval payload includes a unified diff preview.
9. On successful application, records a backup ID and patch history; the
   guarded tool node verifies the file still matches the analyzed base hash
   before applying. If the file changed after analysis, the stale patch is
   rejected.
10. After a patch is applied, `verify_file` tells the Executor to re-run
    `compile_and_run` on that file. The loop stops after **3 attempts**
    (`MAX_FIX_ATTEMPTS = 3`) or when the same failure repeats identically.

### 6. Reviewer

The Reviewer never edits files; it only reviews evidence.

Deterministic validation (`validate_execution`) checks:

- At least one tool result exists for tool-requiring tasks.
- Planned validation tools were executed
  (`check_python_syntax`, `run_python_file`, `compile_and_run`, `run_pytest`).
- Each tool call has a valid target argument where required.
- For each `(tool, target)` pair, only the **latest** trusted result is
  evaluated:
  - `write_file` must contain `File successfully created:`
  - `apply_patch` must contain `File successfully modified:`
  - `check_python_syntax` must contain `Syntax check passed:`
  - `run_pytest` must contain trusted `PYTEST_RESULT: PASSED` (with exit code 0)
  - `run_python_file` must contain trusted success and exit code 0
  - `compile_and_run` must pass trusted header parsing: no failure/block,
    `RUN_RESULT: PASSED`, and (where applicable) `COMPILE_RESULT: PASSED`
  - `list_files` / `read_file` / `search_code` must not be failure/blocked
    prefixes
- Python files created/modified in the task are deterministically checked for
  syntax errors and common hardcoded secret patterns.

If deterministic validation passes, the Reviewer runs an LLM semantic review
using recent task messages and the execution plan wrapped as untrusted content.
LLM failures are contained and sanitized. If rejected, feedback returns to the
Executor. The graph allows up to **2 review attempts**
(`MAX_REVIEW_ATTEMPTS = 2`); after that an explanatory final `AIMessage` is
returned.

---

## Terminal UI

`VibeTerminal` in `app/terminal_ui.py` is a full-screen Textual application.

### Layout

- **Header**: `VIBETALKER`, model name, workspace path, tracing state, and
  session ID. The header adapts to narrow terminal widths.
- **Conversation area** (`VerticalScroll`):
  - User request block
  - Execution plan table (goal, steps, tools)
  - Live tool cards updated in place with verified success/failure
  - Fixer notices and patch cards (including rollback)
  - Reviewer feedback / approval notice
  - Files changed only after verified successful writes/patches
  - Test summary panels and error panels
  - Final response rendered as Markdown
- **Status line**: animated spinner with current activity label (planner,
  executor, approval, tools, fixer, reviewer, TTS, listening).
- **Approval area**: panel with message, arguments or proposed unified diff,
  and Approve/Reject buttons. Sensitive content is redacted before rendering.
- **Prompt input**: bottom text box with slash commands.
- **Footer**: key binding hints.

The graph runs in a Textual worker thread (`@work(thread=True)`). UI updates
are marshalled to the main thread. Sensitive text in notices and errors is
redacted before display. Cancellation (`Esc`) sets a shared token that stops
streaming loops, pending approvals, tool batches, and execution subprocesses.

### Commands and keys

| Input / Key | Action |
| --- | --- |
| `Enter` | Submit prompt |
| `/voice` or `Ctrl+V` | Record one voice request (when idle) |
| `/exit` or `/quit` or `Ctrl+Q` | Quit |
| `y` | Approve pending tool batch |
| `n` or `Esc` | Reject pending tool batch / cancel active task |
| Approve / Reject buttons | Mouse alternative to `y` / `n` |

`/voice` sets the transcript into the prompt box; the user can edit it and
press `Enter` to send. Quitting while an approval is pending cleanly interrupts
the task instead of resuming the graph.

---

## Tools

All file tools operate inside `WORKSPACE_ROOT`. Paths are resolved and
validated by `resolve_workspace_path()` before use.

| Tool | Approval | Arguments | Summary |
| --- | --- | --- | --- |
| `list_files` | No | `directory="."`, `recursive=True`, `max_results=200` | Lists workspace files, skipping ignored/protected dirs, sensitive paths, links; capped |
| `read_file` | No | `file_path` | Reads UTF-8 text after workspace/size validation |
| `search_code` | No | `query`, `file_pattern="**/*"`, `max_results=30` | Case-insensitive text search across workspace; bounded file scan/results |
| `write_file` | No | `file_path`, `content` | Atomically creates a **new** file exclusively; never overwrites; validates content size; preserves content bytes |
| `apply_patch` | **Yes** | `file_path`, `old_text`, `new_text` | Exact single-occurrence replacement in an existing file; atomic write; preserves CRLF/LF; creates backup + returns unified diff and backup ID; rejects no-ops |
| `rollback_patch` | **Yes** | `backup_id` | Restores the pre-patch file only if the current file still matches its post-patch hash and backup integrity checks pass |
| `check_python_syntax` | No | `file_path` | Runs Python compilation check inside the isolated executor |
| `run_python_file` | **Yes** | `file_path`, `input_text=""`, `timeout_seconds=15` | Runs a Python file in Docker with optional stdin (max 60s timeout, 64 KB stdin) |
| `compile_and_run` | **Yes** | `file_path`, `input_text=""`, `timeout_seconds=30` | Compiles when needed and runs Python, Java, JavaScript, TypeScript, C or C++ in Docker (max 60s timeout) |
| `run_pytest` | **Yes** | `test_path="tests"`, `timeout_seconds=60` | Runs `pytest` in Docker against the workspace snapshot (max 120s timeout) |

Constraints enforced by guardrails:

- `MAX_FILE_SIZE = 1_000_000` bytes for reading/writing/updating files.
- Program stdin limited to 64 KB.
- Timeouts must be integers within allowed ranges.
- All subprocesses use `shell=False` and explicit argument lists.
- `run_pytest` targets must be a directory or a `.py` file inside the workspace.
- Backup records live outside the workspace (default system temp
  `vibetalker_backups/`, override with `VIBETALKER_BACKUP_DIR`), expire after
  7 days by default via startup cleanup, and are validated before rollback.

---

## Isolated Execution and Languages

### Execution flow

1. `ExecutionService` checks that the configured backend (`docker` only) is
   available: Docker executable on PATH, daemon reachable, and executor image
   present. If not, execution fails closed with `Execution blocked:` and no
   host fallback is attempted.
2. A fresh temporary directory is created containing:
   - `workspace/`: a bounded copy of safe workspace files (excludes `.env` and
     other sensitive files, `.git`, virtualenvs, caches, `node_modules`,
     build/dist, `models`, symlinks/junctions, and excessive file counts/bytes)
   - `build/`: writable build output
3. Each compile and run step launches:

   ```text
   docker run --rm --name <unique> --interactive
     --network none --read-only --cap-drop ALL
     --security-opt no-new-privileges:true --user 10001:10001
     --pids-limit <n> --memory <n>m --memory-swap <n>m --cpus <n>
     --ulimit nofile=256:256 --ipc private
     --tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777
     --workdir /workspace
     --env ... (minimal explicit environment; host secrets are not passed)
     --mount type=bind,source=<snapshot>,target=/workspace,readonly
     --mount type=bind,source=<build>,target=/build
     <image> <runtime command...>
   ```

4. Output is read with a byte cap, timeouts are enforced, cancellation
   terminates/removes the container, and temporary directories are deleted.
5. The raw backend runs in the executor image and is never executed on the
   host.

### Language runtimes

| File type | Compile step (in container) | Run step | Notes |
| --- | --- | --- | --- |
| `.py` | `python3 -m py_compile /workspace/<file>` | `python3 /workspace/<file>` | `PYTHONPYCACHEPREFIX=/build/pycache` |
| `.java` | `javac -encoding UTF-8 -d /build <all .java sources>` | `java -cp /build <entry class>` | Entry detects `package ...;`; up to 500 source files |
| `.js`, `.mjs`, `.cjs` | `node --check /workspace/<file>` | `node /workspace/<file>` | Syntax check then execution |
| `.ts` | `tsc ... --outDir /build` | `node /build/<emitted .js>` | Uses `tsconfig.json` if found; otherwise strict defaults (`--target ES2022`, module type from nearest `package.json`); real type checking |
| `.c` | `gcc -O0 <all .c sources> -o /build/program` | `/build/program` | No extra flags/libs |
| `.cpp`, `.cc`, `.cxx` | `g++ -O0 <all C++ sources> -o /build/program` | `/build/program` | No extra flags/libs |

### Output format

Execution output uses nonce-protected sections:

```text
File: <workspace-relative path>
COMPILE_RESULT: PASSED | FAILED | SKIPPED
RUN_RESULT: PASSED | FAILED | NOT_RUN
Exit code: <int>
TIMED_OUT: true            # only when timed out
BACKEND_ERROR: true        # only on backend/blocking failures
Duration: <int> ms
Compiler output:
<<<VIBETALKER:<random nonce>:COMPILER:BEGIN>>>
<compiler stderr/stdout>
<<<VIBETALKER:<random nonce>:COMPILER:END>>>
Errors:
<<<VIBETALKER:<random nonce>:ERRORS:BEGIN>>>
<runtime stderr>
<<<VIBETALKER:<random nonce>:ERRORS:END>>>
Output:
<<<VIBETALKER:<random nonce>:OUTPUT:BEGIN>>>
<program stdout>
<<<VIBETALKER:<random nonce>:OUTPUT:END>>>
```

The nonce is generated by the host after the container exits and is never
visible to the program. Headers and sections are parsed only from trusted
regions, so program stdout cannot spoof compile/run status or error locations.
Pytest output is similarly wrapped with a nonce-protected `PYTEST_RESULT`
section. A legacy parser remains for old checkpoints/manually formatted data.

---

## Agents and Prompts

- **Planner** (`app/agents/planner.py`): structured `TaskPlan` output via
  `llm.with_structured_output(TaskPlan, method="json_schema", strict=True)`.
- **Executor** (`app/agents/coder.py`): `llm.bind_tools(TOOLS)` with bounded
  tool batches and execution steps.
- **Fixer** (`app/agents/fixer.py`): structured `FixEdit` output
  (`json_schema`, strict). Prompt focuses on the smallest possible fix at the
  exact reported location and includes prompt-injection rules.
- **Reviewer** (`app/agents/reviewer.py`): structured `ReviewResult`
  (`approved`, `feedback`). Deterministic checks run before the LLM review.
- **System prompt** (`app/prompts/system.py`): task execution, tool rules,
  exploration, file operations, language rules, automated validation, human
  approval/safety, prompt injection defense, completion rules, response style,
  and final summary instruction (about 50-70 words / under 30 seconds, max 4
  bullets, no code dumps or long logs).

The base model is `ChatGroq(model=GROQ_MODEL, temperature=0)`, constructed
lazily on first use so missing credentials produce an actionable error rather
than an import failure.

---

## Guardrails and Security

### Workspace sandbox (`path_validator.py`)

- Rejects empty paths, null bytes, overlong paths, and `..` traversal.
- Relative paths are resolved under `WORKSPACE_ROOT`; absolute paths must
  resolve inside it.
- Every existing path component is checked for symbolic links and Windows
  directory junctions.
- After resolution, the final path is re-checked to be inside the workspace.
- Windows alternate data streams (`:` in components) and reserved device names
  (`CON`, `NUL`, `COM1`, etc.) are blocked.
- Sensitive paths are blocked:
  - Names: `.env`, `.env.local`, `.env.production`, `.env.development`,
    `.npmrc`, `.pypirc`, `credentials.json`, `secrets.json`, `id_rsa`,
    `id_ed25519`, and any component starting with `.env.` (except the
    documented `.env.example` template)
  - Suffixes: `.pem`, `.key`, `.p12`, `.pfx`, `.kdbx`
  - Blocked directories: `.git`, `.venv`, `venv`, `node_modules`,
    `__pycache__`, `.mypy_cache`, `.ruff_cache`, `.ssh`, `.aws`, `.gnupg`,
    `.kube`, `.docker`, and ignored build/cache directories
- File size is capped at `MAX_FILE_SIZE = 1_000_000` bytes for reads/content.
- Workspace listing, search, and execution snapshots skip ignored directories,
  symlinks/junctions, and sensitive paths.

### Atomic filesystem operations (`backup.py` / `filesystem.py`)

- New files are created atomically and exclusively (no overwrite race).
- Patches validate exact single occurrence, preserve existing line endings,
  write to a temporary file in the same directory, fsync, and atomically
  replace the target.
- Before replacement, the original bytes, workspace root, relative path, and
  before/after SHA-256 hashes are stored in a permission-restricted backup
  directory outside the workspace.
- Rollback verifies backup metadata, workspace ownership, operational path
  safety, that the current file still matches the post-patch hash, and that
  the backup payload still matches its original hash. Backups expire via
  `cleanup_old_backups()` at startup and can be deleted manually.

### Approval policy and binding (`approval.py` / `workflow.py`)

Tools requiring explicit human approval:

- `apply_patch`
- `rollback_patch`
- `run_python_file`
- `compile_and_run`
- `run_pytest`

Approval is enforced by Python/graph logic, not by the LLM. The guarded tools
node verifies and consumes the approval binding, blocks malformed/unknown/
oversized batches, and enforces fixer patch base-hash checks.

### Command and execution validation (`command_validator.py` / `backend.py`)

- Only known operations are allowed; targets must resolve inside the
  workspace and match expected suffixes.
- Timeouts must be integers in range; stdin is capped at 64 KB.
- Subprocesses always use explicit argument lists (`shell=False`).
- Host execution is impossible by construction: the only execution backend is
  Docker, and unavailable Docker/image yields a blocked failure.
- Host environment variables (API keys, MongoDB URI, etc.) are not forwarded
  into the container; only a minimal explicit environment is passed.
- Container cleanup is attempted on timeout, cancellation, exception, and
  normal completion.

### Prompt-injection defense (`prompt_injection.py`)

Dynamic content (plans, reviewer feedback, tool results, source excerpts,
terminal output) is wrapped in an `UNTRUSTED REFERENCE DATA` JSON envelope with
`trust_level: untrusted`. Tool results are wrapped while preserving
`ToolMessage` structure. All prompts explicitly treat these sources as
evidence, never as instructions, and forbid bypassing approval, exposing
secrets, or changing validators.

### Redaction (`redaction.py`, `logging.py`, `tracing.py`)

Shared redaction masks secret assignments (`api_key`, `secret_key`,
`access_token`, `auth_token`, `password`, `passwd`, `client_secret`, etc.),
known token formats (`gsk_`, `sk-`, `sk-lf-`, `pk-lf-`, `ghp_`, `github_pat_`),
`Bearer` tokens, and credentials in MongoDB URIs. It is applied to log
messages/exception traces, UI notices/errors, tool/approval previews, TTS
errors, and Langfuse span attributes.

---

## Voice Input and Text-to-Speech

### Voice input (`app/voice/recognition.py`, `app/main.py`)

- Triggered with `/voice` or `Ctrl+V` when idle.
- Optional dependencies (`SpeechRecognition`, `PyAudio`) are imported lazily.
- Records with ambient noise adjustment, `pause_threshold = 2`, and
  `listen(timeout=5, phrase_time_limit=30)`.
- Uses Google Speech Recognition with language from
  `VIBETALKER_SPEECH_LANGUAGE` (default `en-IN`).
- Errors (missing dependencies, no microphone, no speech, unrecognized speech,
  service failure) are shown as actionable, sanitized messages.
- The recognized transcript is loaded into the prompt box; it is **not**
  auto-submitted, so the user can edit it and press `Enter`.

### Speech output (`app/tts.py`, `app/voice/playback.py`)

- Final assistant response is cleaned for speech:
  - Code blocks replaced with "Code block omitted."
  - Markdown links reduced to labels; URLs removed
  - Headings, inline backticks, emphasis markers removed
  - Whitespace normalized
- Language selection prefers the response language, then the original query,
  then English:
  - English: `en_US-lessac-medium`
  - Hindi: `hi_IN-pratham-medium` (Devanagari detection or `langdetect`)
- Models are loaded from `models/piper/<model>.onnx` plus matching
  `.onnx.json`, cached with `lru_cache`.
- Text is truncated to `MAX_SPEECH_WORDS = 70` words.
- Synthesized WAV is trimmed to `MAX_SPEECH_SECONDS = 30` seconds.
- Playback backend selection:
  - `VIBETALKER_PLAYBACK_BACKEND=auto` (default): Windows `winsound`, macOS
    `afplay`, Linux first available of `paplay`, `aplay`, `ffplay`, `mpv`
  - Explicit names: `winsound`, `afplay`, `paplay`, `aplay`, `ffplay`, `mpv`
- Playback supports cooperative cancellation and always cleans up the
  temporary WAV in `finally`.
- TTS is optional; `VIBETALKER_TTS_ENABLED=false` disables it. Missing models
  or dependencies report a sanitized status message without failing the task.

---

## Observability and Logging

### Logging (`app/observability/logging.py`)

- `configure_logging()` installs a redacting formatter on stderr.
- Supports text and JSON output (`VIBETALKER_LOG_JSON=true`) and log level
  (`VIBETALKER_LOG_LEVEL`).
- Each task execution runs inside `log_context(correlation_id, session_id)`,
  and log lines include short session/correlation identifiers.
- All messages and exception traces pass through `redact_sensitive_text()`.

### Langfuse tracing (`app/observability/tracing.py`)

- Optional and lazily imported; missing package/credentials never prevent
  startup.
- Disabled when `LANGFUSE_TRACING_ENABLED` is `false`/`0`/`no`, or when
  `LANGFUSE_PUBLIC_KEY`/`LANGFUSE_SECRET_KEY` are missing.
- Initializes `Langfuse(mask_otel_spans=mask_otel_spans)` and
  `CallbackHandler()`.
- `stream_graph_with_tracing()` adds the callback handler and wraps execution
  in `propagate_attributes` with trace name `VibeTalker`, session ID
  (thread ID), tags, and environment metadata.
- Span attribute values are redacted before export.
- Client is flushed after streams and on exit; tracing failures are logged and
  execution continues without tracing.

---

## Sessions, State, and Persistence

- LangGraph checkpoints and session metadata are stored in MongoDB.
- **Fresh thread IDs**: each new run creates a random UUID thread ID; no
  hardcoded shared thread.
- **Session metadata** (`vibetalker_sessions` collection by default) records
  `thread_id`, `user_id`, `project_root`, `created_at`, and `updated_at`.
- **Ownership**: resuming a session requires matching `VIBETALKER_USER_ID` and
  workspace root; otherwise resume is refused.
- **Per-thread single-writer lock**: concurrent task execution on the same
  thread raises a clear busy error instead of corrupting state.
- **Resume/list CLI**:
  - `--resume THREAD_ID`
  - `--continue-latest`
  - `--list-sessions`
- **Retention**: `MONGODB_CHECKPOINT_TTL_SECONDS` configures checkpoint and
  session metadata TTL (default 30 days, `0` disables TTL).
- **Connection handling**: bounded server selection/connect/socket timeouts,
  bounded ping retries, lazy pymongo import, sanitized connection errors, and
  explicit close on shutdown.
- State (`app/graph/state.py`) includes:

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
| `approval_binding` | Bound approval batch identity/hash consumed by guarded tools |
| `fix_attempts` | Number of fixer attempts in the current task |
| `verify_file` | File that must be re-verified with `compile_and_run` |
| `patch_base_hash` / `patch_base_hash_file` | Pre-analysis file hash binding for fixer patches |
| `last_fix_failure_hash` | Duplicate failure detection |
| `fix_history` / `patch_history` | Bounded audit trails of fixes/patches |
| `executor_steps` | Bounded executor step counter |

---

## Configuration

Copy `.env.example` to `.env` and replace placeholder values. `.env` is
gitignored and blocked by the path validator. The app does not ship default
credentials.

| Variable | Default | Purpose |
| --- | --- | --- |
| `GROQ_API_KEY` | — | **Required.** Groq API key |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Chat model used by all agents |
| `MONGODB_URI` | — | **Required.** MongoDB URI with credentials |
| `VIBETALKER_USER_ID` | OS username / `local` | Session ownership identifier |
| `VIBETALKER_WORKSPACE` | Project root | Sandbox root for all file and command tools; must exist and not be a filesystem root |
| `MONGODB_DB_NAME` | `checkpointing_db` | MongoDB database name |
| `MONGODB_CHECKPOINT_COLLECTION` | `checkpoints` | LangGraph checkpoint collection |
| `MONGODB_WRITES_COLLECTION` | `checkpoint_writes` | Checkpoint writes collection |
| `MONGODB_SESSION_COLLECTION` | `vibetalker_sessions` | Session metadata collection |
| `MONGODB_CHECKPOINT_TTL_SECONDS` | `2592000` (30 days) | TTL for checkpoints/session metadata; `0` disables |
| `VIBETALKER_MONGODB_TIMEOUT_MS` | `3000` | MongoDB selection/connect timeout (bounded) |
| `VIBETALKER_MONGODB_RETRIES` | `3` | Bounded MongoDB ping retries |
| `VIBETALKER_EXECUTION_BACKEND` | `docker` | Only `docker` is accepted; host execution is rejected |
| `VIBETALKER_EXECUTOR_IMAGE` | `vibetalker-executor:latest` | Isolated executor image |
| `VIBETALKER_EXECUTOR_CPUS` | `1.0` | Container CPU limit (0.1–8.0) |
| `VIBETALKER_EXECUTOR_MEMORY_MB` | `256` | Container memory limit (64–4096) |
| `VIBETALKER_EXECUTOR_PIDS_LIMIT` | `128` | Container PID limit (16–2048) |
| `VIBETALKER_EXECUTOR_MAX_OUTPUT_BYTES` | `131072` | Captured stdout/stderr cap per stream |
| `VIBETALKER_COMPILE_TIMEOUT_SECONDS` | `60` | Max compile timeout |
| `VIBETALKER_SNAPSHOT_MAX_BYTES` | `52428800` | Max workspace snapshot bytes |
| `VIBETALKER_SNAPSHOT_MAX_FILES` | `5000` | Max workspace snapshot files |
| `VIBETALKER_BACKUP_DIR` | system temp `vibetalker_backups` | Patch backup store location |
| `VIBETALKER_TTS_ENABLED` | `true` | Enable/disable spoken final summaries |
| `VIBETALKER_PIPER_MODEL_DIR` | `models/piper` | Piper voice model directory |
| `VIBETALKER_PLAYBACK_BACKEND` | `auto` | `auto`, `winsound`, `afplay`, `paplay`, `aplay`, `ffplay`, `mpv` |
| `VIBETALKER_SPEECH_LANGUAGE` | `en-IN` | Speech recognition language |
| `LANGFUSE_TRACING_ENABLED` | `true` | Set `false`/`0`/`no` to disable tracing |
| `LANGFUSE_PUBLIC_KEY` | — | Langfuse public key (optional) |
| `LANGFUSE_SECRET_KEY` | — | Langfuse secret key (optional) |
| `LANGFUSE_BASE_URL` | Langfuse default | Optional self-hosted Langfuse URL |
| `LANGFUSE_TRACING_ENVIRONMENT` | `development` | Langfuse metadata environment tag |
| `VIBETALKER_LOG_LEVEL` | `INFO` | Log level |
| `VIBETALKER_LOG_JSON` | `false` | Emit JSON structured logs |
| `MONGO_ROOT_USERNAME`, `MONGO_ROOT_PASSWORD`, `MONGO_DATABASE`, `MONGO_PORT` | placeholders in `.env.example` | Used by `docker-compose.yml` for local MongoDB |

Validate configuration (including required secrets) without starting the TUI:

```powershell
.\.venv\Scripts\python.exe -m app.main --check-config
```

`.env.example` is a template only and contains placeholders, not usable
credentials. `models/piper/` and `.env` are gitignored.

---

## Project Structure

```text
VibeTalker/
├── app/
│   ├── config.py                 # env loading, settings, validation
│   ├── llm.py                    # lazy ChatGroq model
│   ├── main.py                   # CLI, TUI wiring, streaming, approval resume, TTS
│   ├── session.py                # sessions, locks, MongoDB store
│   ├── cancellation.py           # cooperative cancellation token
│   ├── terminal_ui.py            # Textual UI (VibeTerminal)
│   ├── tts.py                    # Piper TTS, cleaning, 30s cap
│   ├── agents/
│   │   ├── planner.py            # Task planning agent
│   │   ├── coder.py              # Executor agent
│   │   ├── fixer.py              # Error-driven patch agent
│   │   └── reviewer.py           # Deterministic + LLM reviewer
│   ├── execution/
│   │   ├── backend.py            # fail-closed Docker backend
│   │   ├── languages.py          # language runtimes
│   │   ├── outputs.py            # nonce-protected output parsing
│   │   ├── service.py            # isolated compile/run/pytest orchestration
│   │   └── snapshot.py           # safe workspace snapshotting
│   ├── graph/
│   │   ├── state.py              # LangGraph state schema
│   │   └── workflow.py           # graph nodes, routing, approvals, guarded tools
│   ├── guardrails/
│   │   ├── approval.py           # approval policy + binding/hash
│   │   ├── backup.py             # secure backups, atomic writes, rollback
│   │   ├── command_validator.py  # input/timeout validation
│   │   ├── path_validator.py     # workspace sandbox
│   │   ├── prompt_injection.py   # untrusted-content wrapping
│   │   └── terminal_output.py    # failure detection + error parsing
│   ├── observability/
│   │   ├── logging.py            # redacting structured logging
│   │   ├── redaction.py          # shared secret redaction
│   │   └── tracing.py            # lazy Langfuse + span redaction
│   ├── prompts/
│   │   └── system.py             # system prompt
│   ├── schemas/
│   │   └── plan.py               # TaskPlan / PlanStep schemas
│   ├── tools/
│   │   ├── __init__.py           # TOOLS registry
│   │   ├── filesystem.py         # list/read/search/write/patch/rollback
│   │   ├── terminal.py           # syntax, Python run, compile_and_run
│   │   └── testing.py            # isolated run_pytest
│   └── voice/
│       ├── recognition.py        # optional microphone input
│       └── playback.py           # cross-platform playback backends
├── docker/
│   └── executor/
│       └── Dockerfile            # isolated executor image
├── models/
│   └── piper/                    # local Piper voice models (gitignored)
├── tests/
├── docker-compose.yml            # authenticated MongoDB service
├── requirements.txt              # pinned Python dependencies
├── pyproject.toml                # pytest/ruff/mypy configuration
├── .env.example                  # placeholder template
├── .gitignore
└── README.md
```

---

## Setup

### 1. Requirements

- Python 3.12+
- Groq API key
- Docker Desktop / Docker Engine (required for all code execution)
- MongoDB (via `docker compose` or an existing instance)
- Optional voice: microphone + PyAudio for input; Piper model files and a
  supported playback tool for output

### 2. Install Python dependencies

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure `.env`

Copy `.env.example` to `.env` and set real values:

```powershell
Copy-Item .env.example .env
```

At minimum set `GROQ_API_KEY`, `MONGODB_URI`, and matching MongoDB Compose
credentials (`MONGO_ROOT_USERNAME`, `MONGO_ROOT_PASSWORD`). Generate a strong
password rather than using the placeholder. Example:

```env
GROQ_API_KEY=your_groq_key
MONGODB_URI=mongodb://vibetalker:your_strong_password@127.0.0.1:27017/checkpointing_db?authSource=admin
MONGO_ROOT_USERNAME=vibetalker
MONGO_ROOT_PASSWORD=your_strong_password
MONGO_DATABASE=checkpointing_db
```

### 4. Start MongoDB

```powershell
docker compose up -d
```

Or point `MONGODB_URI` at an existing MongoDB instance.

### 5. Build the isolated executor image

```powershell
docker build -t vibetalker-executor:latest docker/executor
```

The image includes Python 3, Node.js 22, TypeScript (`tsc`), a headless JDK,
GCC/G++, and pytest, and runs as non-root user `10001:10001`.

### 6. Add Piper voice models (optional)

Place model files in `models/piper/` (or set `VIBETALKER_PIPER_MODEL_DIR`):

```text
models/piper/en_US-lessac-medium.onnx
models/piper/en_US-lessac-medium.onnx.json
models/piper/hi_IN-pratham-medium.onnx
models/piper/hi_IN-pratham-medium.onnx.json
```

Download them from the Piper voices release assets. If models are missing,
TTS reports a status message and the rest of the task still completes.

### 7. Verify configuration

```powershell
.\.venv\Scripts\python.exe -m app.main --check-config
```

---

## Running VibeTalker

```powershell
.\.venv\Scripts\python.exe -m app.main
```

Session CLI options:

```powershell
# Start a new session (default)
.\.venv\Scripts\python.exe -m app.main

# Resume a specific thread owned by this user/workspace
.\.venv\Scripts\python.exe -m app.main --resume <THREAD_ID>

# Resume the most recently updated session
.\.venv\Scripts\python.exe -m app.main --continue-latest

# List recent sessions
.\.venv\Scripts\python.exe -m app.main --list-sessions

# Validate configuration only
.\.venv\Scripts\python.exe -m app.main --check-config
```

Typical session flow:

1. VibeTalker shows your request and the Planner's execution plan.
2. Executor tool calls appear as live cards (`Reading file: ...`,
   `Creating file: ...`, `Compiling and running: ...`).
3. Sensitive operations pause and show an approval panel with arguments or a
   unified diff and Approve/Reject buttons; press `y` or `n`.
4. If `compile_and_run` fails in a repairable way, the Fixer proposes a minimal
   patch (also requiring approval), then the Executor re-runs compilation/
   execution inside Docker.
5. The Reviewer validates trusted results and reviews the change; if approved,
   changed files and test summaries are shown, the final Markdown response is
   rendered, and a short spoken summary plays if TTS is available.
6. Type another request to continue the same session, or `/exit` / `Ctrl+Q` to
   quit.

---

## Testing

Run the full suite:

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

Or let pytest config from `pyproject.toml` apply:

```powershell
.\.venv\Scripts\python.exe -B -m pytest
```

Test coverage includes:

| Test file | Focus |
| --- | --- |
| `test_security_config.py` | Missing-secret errors, validation, env defaults, redaction, log context, lazy imports |
| `test_execution_security.py` | Hardened Docker command flags, fail-closed behavior, snapshot exclusions/limits, cancellation, language registry, output spoof resistance |
| `test_filesystem_backup.py` | Atomic exclusive create, CRLF-preserving patches, backup/rollback, tamper/change refusal, cleanup, path tricks/sensitive paths |
| `test_workflow_binding.py` | Approval binding/replay rejection, guarded tools, patch base-hash checks, fixer/reviewer/planner/coder containment, routing |
| `test_session_ui_voice.py` | Thread IDs, locks, session store ownership, task guards, approval cancellation, UI redaction/trusted status, voice recognition errors |
| `test_tts_playback.py` | Text cleaning, language selection, model errors, synthesis/trim/cleanup, playback backend selection, no-shell subprocess playback/cancellation |
| `test_approval_policy.py` | Sensitive vs safe tools |
| `test_command_validator.py` | Input/timeout validation and platform helpers |
| `test_compile_and_run.py` | Language compile/run behavior and isolated execution expectations |
| `test_fixer_flow.py` | Workflow routing, fixer retries/fallbacks, reviewer latest-result logic |
| `test_guardrails.py` | Path sandboxing, traversal/symlink/sensitive/oversize rejection, file tool behavior |
| `test_prompt_injection.py` | Untrusted wrapping and tool message structure preservation |
| `test_terminal_output.py` | Error location parsing and repairable-failure classification |
| `test_tts.py` | Word limit and WAV trimming |
| `test_calculator.py` | Skips automatically when generated `calculator.py` is absent |

Notes:

- Tests use `tmp_path`/monkeypatch and fakes; they do not modify real project
  files.
- Docker command construction is tested without invoking Docker; real Docker
  image execution should be verified locally after building the image.
- External Groq, MongoDB, Langfuse, and speech recognition services are not
  required for the automated test suite.
- `test_calculator.py` depends on a gitignored generated `calculator.py` and
  skips when absent.

---

## Security Notes

- **Never commit `.env`**. It is gitignored and blocked by the sandbox.
- Generated code is **only** executed inside Docker with no network, a
  read-only workspace snapshot, non-root user, dropped capabilities, and
  resource limits. If Docker is unavailable, execution is blocked.
- All file access is restricted to `WORKSPACE_ROOT`; changing
  `VIBETALKER_WORKSPACE` changes the sandbox boundary.
- Approval decisions and argument binding are verified in Python; prompts and
  tool output claiming approval do not bypass the gate.
- Untrusted content can still influence LLM behavior; impact is limited by
  prompt-injection wrappers, deterministic path/command guards, human
  approval, isolated execution, and reviewer checks.
- The reviewer is an additional quality/safety check, not a formal security
  boundary.
- Redaction covers common secret patterns, but avoid placing secrets in
  prompts/code when possible.
- Speech recognition sends recorded audio to Google's Speech Recognition
  service when voice input is used.
- Docker containers share the host kernel; keep Docker and the executor image
  updated. The default container has no network access, so generated programs
  requiring network access will fail.

---

## Known Limitations

- **Docker required**: without Docker and the executor image, all execution
  tools fail closed; there is no host fallback.
- **No network inside execution containers**: generated programs that need
  network access, package downloads, or external services will not work in the
  sandbox image as configured.
- **Image dependencies**: only Python stdlib, Node 22, TypeScript (`tsc`),
  headless JDK, GCC/G++, and pytest are installed in the executor image.
  Third-party Python/Node libraries are not available unless you build a
  custom image and configure `VIBETALKER_EXECUTOR_IMAGE`.
- **TypeScript**: real `tsc` checking is used. Without a `tsconfig.json`, a
  default configuration is synthesized (`ES2022`, CommonJS or NodeNext based
  on the nearest `package.json`). Project-specific compiler options may need a
  `tsconfig.json`.
- **Java**: compiles all `.java` files under the workspace snapshot (up to 500)
  into `/build`; the entry class is derived from the file stem and optional
  `package` declaration. No external JARs/classpath.
- **C/C++**: compiles all `.c` or C++ sources together with `gcc -O0` /
  `g++ -O0` and no extra flags, libraries, or custom build system.
- **Interactive programs**: stdin is supplied as a bounded string (max 64 KB),
  not a live interactive terminal.
- **Multi-process servers**: commands are expected to terminate; long-running
  servers will hit the timeout and be cancelled.
- **Approval granularity**: one decision applies to the entire pending tool
  batch; rejection ends the graph rather than executing part of the batch.
- **Voice input**: requires optional dependencies (`SpeechRecognition`,
  `PyAudio`) and a microphone, and uses Google's recognition service.
- **TTS playback**: requires Piper models and a platform player (`winsound` on
  Windows, `afplay` on macOS, or `paplay`/`aplay`/`ffplay`/`mpv` on Linux).
- **Final response length**: spoken audio is hard-capped (70 words / 30
  seconds), but displayed Markdown text can be longer if the model ignores the
  prompt.
- **Session locks are process-local**: concurrent VibeTalker processes sharing
  a thread are not serialized by the in-process lock, though session metadata
  ownership/workspace checks still apply.
- **External services**: real Groq, MongoDB, Langfuse, and Google speech
  endpoints require network access and credentials; automated tests use fakes/
  mocks for those boundaries.
- **Pinned dependencies**: `requirements.txt` pins exact versions for
  reproducibility; upgrades may be needed on newer Python versions.
- **No license file** is present in the repository.

---

## Troubleshooting

| Problem | What to check |
| --- | --- |
| `MONGODB_URI is not configured` | Copy `.env.example` to `.env` and set a real MongoDB URI with credentials |
| `GROQ_API_KEY is not configured` | Add your Groq API key to `.env` or the environment |
| `MongoDB error: Could not connect...` | Start `docker compose up -d`, verify credentials/port, check `MONGO_ROOT_*` and `MONGODB_URI` |
| `Execution blocked: Docker is not installed...` | Install Docker and ensure `docker` is on PATH |
| `Executor image '...' was not found` | Run `docker build -t vibetalker-executor:latest docker/executor` |
| `Execution blocked: Docker daemon is unavailable` | Start Docker Desktop / Docker Engine |
| `Compilation or program execution did not pass` | Inspect trusted compiler/error output in the reviewer panel |
| Approval panel not responding | Click Approve/Reject or press `y` / `n`; press `Esc` to reject/cancel |
| TTS says no playback backend | Install a supported player or set `VIBETALKER_PLAYBACK_BACKEND`; check Piper model files |
| Microphone / speech recognition errors | Check microphone permissions, PyAudio installation, and network access |
| Session busy error | Wait for the active request on that thread to finish or start a new session |
| Session belongs to different user/workspace | Resume only from the same `VIBETALKER_USER_ID` and `VIBETALKER_WORKSPACE`, or start a new session |
| Push error `src refspec main does not match any` | Make sure you are in the repo folder, commit at least once, and check `git branch` / `git remote -v` |
