import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# Project root
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Workspace that the coding agent is allowed to access
WORKSPACE_ROOT = Path(
    os.getenv("VIBETALKER_WORKSPACE", str(PROJECT_ROOT))
).expanduser().resolve()

# Files and directories to ignore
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

MAX_FILE_SIZE = 1_000_000

# LLM configuration
GROQ_MODEL = os.getenv(
    "GROQ_MODEL",
    "openai/gpt-oss-120b"
)

# Database
MONGODB_URI = os.getenv(
    "MONGODB_URI",
    "mongodb://admin:admin@localhost:27017"
)