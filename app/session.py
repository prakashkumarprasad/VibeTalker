"""Session isolation, metadata, MongoDB connection handling, and locks."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import RuntimeSettings
from .observability.redaction import redact_sensitive_text

logger = logging.getLogger(__name__)

THREAD_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")


class SessionError(RuntimeError):
    """Base class for secret-free session management failures."""


class SessionNotFound(SessionError):
    """Raised when a requested conversation thread does not exist."""


class SessionMismatch(SessionError):
    """Raised when a thread belongs to a different user or workspace."""


class SessionBusy(SessionError):
    """Raised when another operation is already running on a thread."""


def generate_thread_id() -> str:
    """Return a fresh unpredictable conversation thread identifier."""

    return str(uuid.uuid4())


def validate_thread_id(thread_id: str) -> str:
    if not isinstance(thread_id, str) or not THREAD_ID_PATTERN.fullmatch(
        thread_id.strip()
    ):
        raise SessionError(
            "Invalid thread ID. Use a thread ID printed when a session starts."
        )
    return thread_id.strip()


def _int_env(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


@dataclass(frozen=True)
class SessionInfo:
    thread_id: str
    user_id: str
    project_root: str
    created_at: datetime
    updated_at: datetime

    def as_dict(self) -> dict[str, Any]:
        return {
            "thread_id": self.thread_id,
            "user_id": self.user_id,
            "project_root": self.project_root,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class SessionLockRegistry:
    """In-process single-writer lock per conversation thread."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    @contextmanager
    def acquire(self, thread_id: str) -> Iterator[None]:
        with self._guard:
            lock = self._locks.setdefault(thread_id, threading.Lock())

        if not lock.acquire(blocking=False):
            raise SessionBusy(
                "This conversation is already processing another request. "
                "Wait for it to finish or start a new session."
            )
        try:
            yield
        finally:
            lock.release()


class MongoSessionStore:
    """Owns the MongoClient, checkpoint saver, session metadata, and health."""

    def __init__(self, settings: RuntimeSettings) -> None:
        self.settings = settings
        self.client = None
        self.checkpointer = None
        self._sessions = None
        self._timeout_ms = _int_env(
            "VIBETALKER_MONGODB_TIMEOUT_MS", 3000, 100, 60000
        )
        self._retries = _int_env(
            "VIBETALKER_MONGODB_RETRIES", 3, 1, 20
        )

    def connect(self) -> "MongoSessionStore":
        """Connect, ping with bounded retries, and initialize indexes."""

        if self.client is not None and self.checkpointer is not None:
            return self

        uri = (self.settings.mongodb_uri or "").strip()
        if not uri:
            raise SessionError(
                "MONGODB_URI is not configured. Copy .env.example to .env and "
                "set a MongoDB connection URI with local credentials."
            )

        if not uri.startswith(("mongodb://", "mongodb+srv://")):
            raise SessionError(
                "MONGODB_URI must start with mongodb:// or mongodb+srv://."
            )

        try:
            from pymongo import ASCENDING, DESCENDING, MongoClient
            from pymongo.errors import PyMongoError
            from langgraph.checkpoint.mongodb import MongoDBSaver
        except ImportError as exc:  # pragma: no cover - dependency issue
            raise SessionError(
                "MongoDB dependencies are not installed. Install "
                "requirements.txt before starting VibeTalker."
            ) from exc

        client = None
        try:
            client = MongoClient(
                uri,
                serverSelectionTimeoutMS=self._timeout_ms,
                connectTimeoutMS=self._timeout_ms,
                socketTimeoutMS=max(self._timeout_ms * 2, 5000),
                maxPoolSize=20,
                retryWrites=True,
                appname="VibeTalker",
            )

            last_error: Exception | None = None
            for attempt in range(1, self._retries + 1):
                try:
                    client.admin.command("ping")
                    last_error = None
                    break
                except PyMongoError as exc:
                    last_error = exc
                    logger.warning(
                        "MongoDB ping attempt %s/%s failed: %s",
                        attempt,
                        self._retries,
                        redact_sensitive_text(str(exc)),
                    )
                    if attempt < self._retries:
                        time.sleep(min(2 ** (attempt - 1) * 0.5, 4))

            if last_error is not None:
                raise SessionError(
                    "Could not connect to MongoDB after "
                    f"{self._retries} attempts. Check that MongoDB is running "
                    "and that MONGODB_URI credentials are correct. "
                    f"Detail: {redact_sensitive_text(str(last_error))}"
                ) from last_error

            ttl = self.settings.checkpoint_ttl_seconds
            checkpointer = MongoDBSaver(
                client,
                db_name=self.settings.mongodb_db_name,
                checkpoint_collection_name=self.settings.mongodb_checkpoint_collection,
                writes_collection_name=self.settings.mongodb_writes_collection,
                ttl=ttl,
            )

            db = client[self.settings.mongodb_db_name]
            sessions = db[self.settings.mongodb_session_collection]

            try:
                sessions.create_index(
                    [("thread_id", ASCENDING)],
                    unique=True,
                    name="thread_id_unique",
                )
                if ttl is not None:
                    try:
                        sessions.create_index(
                            [("updated_at", ASCENDING)],
                            expireAfterSeconds=ttl,
                            name="updated_at_ttl",
                        )
                    except PyMongoError as exc:
                        # Existing index options may differ; do not destroy data.
                        logger.warning(
                            "Could not create session TTL index: %s",
                            redact_sensitive_text(str(exc)),
                        )
            except PyMongoError as exc:
                raise SessionError(
                    "Could not initialize session metadata indexes: "
                    + redact_sensitive_text(str(exc))
                ) from exc

            self.client = client
            self.checkpointer = checkpointer
            self._sessions = sessions
            logger.info(
                "Connected to MongoDB database '%s' (checkpoint TTL=%s).",
                self.settings.mongodb_db_name,
                ttl,
            )
            return self

        except SessionError:
            if client is not None:
                client.close()
            raise
        except Exception as exc:
            if client is not None:
                client.close()
            raise SessionError(
                "MongoDB initialization failed: "
                + redact_sensitive_text(str(exc))
            ) from exc

    def close(self) -> None:
        if self.client is not None:
            try:
                self.client.close()
            except Exception:
                logger.warning("Error while closing MongoDB client.")
        self.client = None
        self.checkpointer = None
        self._sessions = None

    def __enter__(self) -> "MongoSessionStore":
        return self.connect()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _require_connected(self) -> None:
        if self._sessions is None:
            raise SessionError("Session store is not connected.")

    def _project_root(self) -> str:
        return str(Path(self.settings.workspace_root).resolve())

    def _doc_to_info(self, doc: dict[str, Any]) -> SessionInfo:
        return SessionInfo(
            thread_id=str(doc["thread_id"]),
            user_id=str(doc["user_id"]),
            project_root=str(doc["project_root"]),
            created_at=doc["created_at"],
            updated_at=doc["updated_at"],
        )

    def create_session(
        self,
        *,
        thread_id: str | None = None,
    ) -> SessionInfo:
        """Create and persist metadata for a fresh conversation thread."""

        self._require_connected()
        thread_id = validate_thread_id(thread_id) if thread_id else generate_thread_id()
        now = datetime.now(timezone.utc)
        doc = {
            "thread_id": thread_id,
            "user_id": self.settings.user_id,
            "project_root": self._project_root(),
            "created_at": now,
            "updated_at": now,
        }
        self._sessions.insert_one(dict(doc))
        logger.info("Created new isolated session thread_id=%s", thread_id)
        return self._doc_to_info(doc)

    def resume_session(self, thread_id: str) -> SessionInfo:
        """Validate ownership/workspace and touch an existing thread."""

        self._require_connected()
        thread_id = validate_thread_id(thread_id)
        doc = self._sessions.find_one({"thread_id": thread_id})
        if not doc:
            raise SessionNotFound(
                f"Session '{thread_id}' was not found. Start a new session "
                "instead of resuming an unknown thread ID."
            )
        if (
            str(doc.get("user_id")) != self.settings.user_id
            or str(doc.get("project_root")) != self._project_root()
        ):
            raise SessionMismatch(
                "Session belongs to a different user or workspace and "
                "cannot be resumed here."
            )
        now = datetime.now(timezone.utc)
        self._sessions.update_one(
            {"thread_id": thread_id},
            {"$set": {"updated_at": now}},
        )
        doc["updated_at"] = now
        logger.info("Resumed session thread_id=%s", thread_id)
        return self._doc_to_info(doc)

    def latest_session(self) -> SessionInfo | None:
        self._require_connected()
        doc = self._sessions.find_one(
            {
                "user_id": self.settings.user_id,
                "project_root": self._project_root(),
            },
            sort=[("updated_at", -1)],
        )
        return self._doc_to_info(doc) if doc else None

    def list_sessions(self, limit: int = 20) -> list[SessionInfo]:
        self._require_connected()
        cursor = (
            self._sessions.find(
                {
                    "user_id": self.settings.user_id,
                    "project_root": self._project_root(),
                }
            )
            .sort("updated_at", -1)
            .limit(max(1, min(limit, 100)))
        )
        return [self._doc_to_info(doc) for doc in cursor]

    def touch_session(self, thread_id: str) -> None:
        if self._sessions is None:
            return
        try:
            self._sessions.update_one(
                {"thread_id": thread_id},
                {"$set": {"updated_at": datetime.now(timezone.utc)}},
            )
        except Exception:
            logger.warning(
                "Could not update session timestamp for %s", thread_id
            )
