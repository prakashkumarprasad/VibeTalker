# VibeTalker

VibeTalker is an autonomous terminal coding assistant built with LangGraph and
a Textual full-screen TUI. It plans a task, writes or patches workspace files,
asks for human approval before sensitive operations, compiles and runs code,
reads terminal errors to fix bugs automatically (up to 3 attempts), reviews the
result, and speaks a short final summary (capped at about 30 seconds).

## Requirements

- Python 3.12+
- A Groq API key (`GROQ_API_KEY`)
- MongoDB running locally (see `docker-compose.yml`) for LangGraph checkpoints
- Optional: Langfuse keys (`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`)
- Compilers/runtimes for the languages you use:
  - Python 3
  - Java (`javac`, `java`)
  - Node.js 22+ (JavaScript and TypeScript type stripping)
  - GCC/G++ (C and C++)
- Piper voice models in `models/piper/` (for speech output)

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create a `.env` file in the project root:

```env
GROQ_API_KEY=your_key_here
MONGODB_URI=mongodb://admin:admin@localhost:27017
# Optional
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_TRACING_ENABLED=true
GROQ_MODEL=openai/gpt-oss-120b
VIBETALKER_WORKSPACE=
```

Start MongoDB if needed:

```powershell
docker compose up -d
```

## Run

```powershell
.\.venv\Scripts\python.exe -m app.main
```

TUI shortcuts:

- `Enter` submit the prompt
- `/voice` or `Ctrl+V` record a voice request
- `/exit` or `Ctrl+Q` quit
- `y` / `n` (or the Approve / Reject buttons) answer an approval prompt

## Architecture

- Planner -> Executor -> Approval -> Tools -> Fixer (on failed
  `compile_and_run`) -> Reviewer
- Tools are sandboxed to the workspace with path, command, approval and
  prompt-injection guardrails
- `compile_and_run` supports Python, Java, JavaScript, TypeScript, C and C++
- Failed compile/run output is parsed to locate the exact file and line, and
  the Fixer proposes a minimal `apply_patch` that still requires human approval
- The Reviewer checks the latest per-file tool and compile/run results

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```
