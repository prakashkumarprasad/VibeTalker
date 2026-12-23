import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.panel import Panel

from app import main as main_module
from app.agents import planner
from app.cancellation import CancellationToken
from app.config import ExecutionSettings, RuntimeSettings
from app.graph import workflow
from app.session import (
    MongoSessionStore,
    SessionBusy,
    SessionError,
    SessionLockRegistry,
    SessionMismatch,
    SessionNotFound,
    generate_thread_id,
    validate_thread_id,
)
from app.terminal_ui import VibeTerminal, get_field
from app.voice import recognition


def make_settings(tmp_path, **overrides):
    values = dict(
        workspace_root=tmp_path.resolve(),
        mongodb_uri="mongodb://localhost:27017/test",
        mongodb_db_name="vibetalker",
        mongodb_session_collection="sessions",
        mongodb_checkpoint_collection="checkpoints",
        mongodb_writes_collection="writes",
        groq_model="openai/gpt-oss-120b",
        execution=ExecutionSettings(
            backend="docker",
            image="vibetalker-executor:latest",
            cpus=1.0,
            memory_mb=256,
            pids_limit=128,
            max_output_bytes=128 * 1024,
            compile_timeout_seconds=60,
            snapshot_max_bytes=50 * 1024 * 1024,
            snapshot_max_files=5000,
            network="none",
        ),
        checkpoint_ttl_seconds=None,
        user_id="user-1",
    )
    values.update(overrides)
    return RuntimeSettings(**values)


# -------------------- SESSION IDS AND LOCKS --------------------


def test_thread_id_validation_and_generation():
    generated = generate_thread_id()
    assert validate_thread_id(generated) == generated
    assert validate_thread_id("  " + "a" * 8 + "  ") == "a" * 8

    for invalid in (
        "",
        "short",
        "../escape",
        "thread/with/slash",
        "thread with space",
        "a" * 200,
    ):
        with pytest.raises(SessionError):
            validate_thread_id(invalid)


def test_session_lock_rejects_concurrent_and_overlapping_holders():
    registry = SessionLockRegistry()

    with registry.acquire("thread-1234"):
        with pytest.raises(SessionBusy):
            with registry.acquire("thread-1234"):
                pass

        results = []

        def contender():
            try:
                with registry.acquire("thread-1234"):
                    results.append("acquired")
            except SessionBusy:
                results.append("busy")

        thread = threading.Thread(target=contender)
        thread.start()
        thread.join(timeout=5)
        assert results == ["busy"]

        # A different thread ID is independent.
        with registry.acquire("thread-5678"):
            pass

    with registry.acquire("thread-1234"):
        pass


# -------------------- MONGO SESSION STORE --------------------


class FakeSessions:
    def __init__(self):
        self.docs = {}
        self.inserts = 0

    def insert_one(self, doc):
        self.inserts += 1
        if doc["thread_id"] in self.docs:
            raise SessionError("duplicate")
        self.docs[doc["thread_id"]] = dict(doc)

    def find_one(self, query, sort=None):
        matches = [
            dict(doc)
            for doc in self.docs.values()
            if all(doc.get(key) == value for key, value in query.items())
        ]
        if not matches:
            return None
        if sort:
            matches.sort(
                key=lambda item: item.get(sort[0][0]), reverse=sort[0][1] < 0
            )
        return matches[0]

    def find(self, query):
        return FakeCursor(
            [
                dict(doc)
                for doc in self.docs.values()
                if all(doc.get(key) == value for key, value in query.items())
            ]
        )

    def update_one(self, query, update):
        for doc in self.docs.values():
            if all(doc.get(key) == value for key, value in query.items()):
                doc.update(update.get("$set", {}))
                return

    def create_index(self, *args, **kwargs):
        return "ok"


class FakeCursor:
    def __init__(self, docs):
        self.docs = docs

    def sort(self, field, direction):
        self.docs.sort(
            key=lambda item: item.get(field),
            reverse=direction < 0,
        )
        return self

    def limit(self, count):
        self.docs = self.docs[:count]
        return self

    def __iter__(self):
        return iter(self.docs)


def test_session_store_requires_valid_uri(tmp_path):
    base = make_settings(tmp_path)
    store = MongoSessionStore(
        RuntimeSettings(
            workspace_root=tmp_path,
            mongodb_uri="",
            mongodb_db_name=base.mongodb_db_name,
            mongodb_checkpoint_collection=base.mongodb_checkpoint_collection,
            mongodb_writes_collection=base.mongodb_writes_collection,
            mongodb_session_collection=base.mongodb_session_collection,
            groq_model=base.groq_model,
            execution=base.execution,
            checkpoint_ttl_seconds=base.checkpoint_ttl_seconds,
            user_id=base.user_id,
        )
    )
    with pytest.raises(SessionError) as exc_info:
        store.connect()
    assert "MONGODB_URI" in str(exc_info.value)

    invalid = make_settings(tmp_path, mongodb_uri="http://not-mongo")
    store = MongoSessionStore(invalid)
    with pytest.raises(SessionError) as exc_info:
        store.connect()
    assert "mongodb://" in str(exc_info.value)


def test_session_metadata_lifecycle_and_isolation(tmp_path):
    settings = make_settings(tmp_path)
    store = MongoSessionStore(settings)
    sessions = FakeSessions()
    store._sessions = sessions

    with pytest.raises(SessionError):
        store.create_session(thread_id="badtraversal/../x")

    first = store.create_session()
    assert first.user_id == "user-1"
    assert first.project_root == str(tmp_path.resolve())
    assert first.thread_id in sessions.docs

    second = store.create_session(thread_id="thread-abcdefgh")
    assert second.thread_id == "thread-abcdefgh"
    assert sessions.inserts == 2

    resumed = store.resume_session(first.thread_id)
    assert resumed.thread_id == first.thread_id

    with pytest.raises(SessionNotFound):
        store.resume_session("missing-thread-id")

    # Different user cannot resume the thread.
    other_store = MongoSessionStore(
        make_settings(tmp_path, user_id="user-2")
    )
    other_store._sessions = sessions
    with pytest.raises(SessionMismatch):
        other_store.resume_session(first.thread_id)
    assert other_store.list_sessions() == []

    # Different workspace cannot resume the thread either.
    other_workspace = tmp_path / "other"
    other_workspace.mkdir()
    workspace_store = MongoSessionStore(
        make_settings(other_workspace, user_id="user-1")
    )
    workspace_store._sessions = sessions
    with pytest.raises(SessionMismatch):
        workspace_store.resume_session(first.thread_id)

    store.touch_session(second.thread_id)
    listed = store.list_sessions()
    assert {item.thread_id for item in listed} == {
        first.thread_id,
        second.thread_id,
    }
    latest = store.latest_session()
    assert latest is not None

    store.close()
    with pytest.raises(SessionError):
        store.list_sessions()


# -------------------- EXECUTE TASK GUARDS --------------------


class RecordingUI:
    def __init__(self):
        self.events = []
        self.cancellation_token = CancellationToken()

    def reset_task(self):
        self.events.append(("reset",))

    def handle_stream_part(self, part):
        self.events.append(("stream", part.get("type")))

    def show_request(self, query):
        self.events.append(("request", query))

    def show_error(self, message):
        self.events.append(("error", message))

    def show_notice(self, message):
        self.events.append(("notice", message))

    def stop_status(self):
        self.events.append(("stop_status",))

    def set_status(self, message):
        self.events.append(("status", message))

    def show_summary(self):
        self.events.append(("summary",))

    def show_final_response(self, response):
        self.events.append(("final", response))


class FakeState:
    values = {"messages": []}
    tasks = []


class FakeGraph:
    def __init__(self, result=None):
        self.result = result or {"messages": []}
        self.inputs = []
        self.streamed = []
        self.state = FakeState()

    def get_state(self, config):
        return self.state

    def stream(self, payload, config=None, **kwargs):
        self.inputs.append(payload)
        yield {"type": "values", "data": self.result}


def test_execute_task_requires_thread_id():
    ui = RecordingUI()
    main_module.execute_task(
        graph=FakeGraph(),
        query="hello",
        config={},
        langfuse_client=None,
        langfuse_handler=None,
        ui=ui,
    )
    assert ("error", "No conversation thread ID was configured; refusing to run.") in ui.events


def test_execute_task_rejects_busy_thread():
    registry = SessionLockRegistry()
    ui = RecordingUI()
    graph = FakeGraph()

    with registry.acquire("busy-thread-1234"):
        main_module.execute_task(
            graph=graph,
            query="hello",
            config={"configurable": {"thread_id": "busy-thread-1234"}},
            langfuse_client=None,
            langfuse_handler=None,
            ui=ui,
            locks=registry,
        )

    assert graph.inputs == []
    assert any(
        event[0] == "error" and "already processing" in event[1]
        for event in ui.events
    )


def test_execute_task_handles_missing_response_and_touch_session():
    calls = []

    class Store:
        def touch_session(self, thread_id):
            calls.append(thread_id)

    ui = RecordingUI()
    graph = FakeGraph(result={"messages": []})
    main_module.execute_task(
        graph=graph,
        query="hello",
        config={"configurable": {"thread_id": "thread-xyz12345"}},
        langfuse_client=None,
        langfuse_handler=None,
        ui=ui,
        locks=SessionLockRegistry(),
        session_store=Store(),
        token=CancellationToken(),
    )

    assert calls == ["thread-xyz12345"]
    assert ("summary",) in ui.events
    assert any(
        event[0] == "error" and "No final assistant response" in event[1]
        for event in ui.events
    )


def test_execute_task_returns_final_response_and_cancels_speech(monkeypatch):
    speech_calls = []

    def fake_speak(**kwargs):
        speech_calls.append(kwargs)
        return True

    monkeypatch.setattr(main_module, "speak_text", fake_speak)

    class FakeMessage:
        def __init__(self, content):
            self.content = content
            self.type = "ai"
            self.tool_calls = []

    class Graph(FakeGraph):
        pass

    ui = RecordingUI()
    graph = Graph(
        result={"messages": [FakeMessage("All done.")]}
    )
    main_module.execute_task(
        graph=graph,
        query="do it",
        config={"configurable": {"thread_id": "thread-final-123"}},
        langfuse_client=None,
        langfuse_handler=None,
        ui=ui,
        locks=SessionLockRegistry(),
        token=CancellationToken(),
        session_store=None,
    )

    assert ("final", "All done.") in ui.events
    assert len(speech_calls) == 1
    assert speech_calls[0]["reference_text"] == "do it"


def test_invoke_with_approval_rejects_when_cancelled(monkeypatch):
    token = CancellationToken()
    token.cancel()

    results = iter(
        [
            {"__interrupt__": [SimpleNamespace(value={"type": "tool_approval"})]},
            {"messages": []},
        ]
    )
    calls = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        return next(results)

    monkeypatch.setattr(main_module, "run_graph_with_activity", fake_run)

    class UI:
        is_quitting = False

        def request_approval(self, payload):
            raise AssertionError("cancelled task must not ask for approval")

    result = main_module.invoke_with_approval(
        graph=object(),
        inputs={"messages": []},
        config={},
        langfuse_client=None,
        langfuse_handler=None,
        ui=UI(),
        token=token,
    )

    assert result == {"messages": []}
    assert len(calls) == 2
    resume_payload = calls[1]["payload"]
    assert resume_payload.resume == {"decision": "reject"}


def test_invoke_with_approval_raises_when_ui_is_quitting(monkeypatch):
    results = iter(
        [
            {"__interrupt__": [SimpleNamespace(value={"type": "tool_approval"})]},
        ]
    )
    monkeypatch.setattr(
        main_module,
        "run_graph_with_activity",
        lambda **kwargs: next(results),
    )

    class QuittingUI:
        is_quitting = True

        def request_approval(self, payload):
            return "approve"

    with pytest.raises(KeyboardInterrupt):
        main_module.invoke_with_approval(
            graph=object(),
            inputs={"messages": []},
            config={},
            langfuse_client=None,
            langfuse_handler=None,
            ui=QuittingUI(),
        )


def test_message_extraction_prefers_latest_final_assistant_message():
    from langchain_core.messages import AIMessage, HumanMessage

    assert main_module.get_message_text("hello") == "hello"
    assert main_module.get_message_text(
        [{"type": "text", "text": "a"}, {"type": "image"}, "b"]
    ) == "a\nb"

    messages = [
        AIMessage(content="old", tool_calls=[]),
        HumanMessage(content="next"),
        AIMessage(
            content="intermediate",
            tool_calls=[
                {"name": "read_file", "args": {}, "id": "c1", "type": "tool_call"}
            ],
        ),
        AIMessage(content="latest"),
    ]
    assert main_module.get_final_assistant_response(messages) == "latest"


# -------------------- UI HELPERS AND REDACTION --------------------


def make_ui():
    return VibeTerminal(task_handler=lambda q, ui: None, voice_handler=lambda ui: None)


def test_terminal_ui_compile_status_uses_trusted_sections():
    ui = make_ui()
    passed = (
        "File: a.py\n"
        "COMPILE_RESULT: PASSED\n"
        "RUN_RESULT: PASSED\n"
        "Exit code: 0\n"
    )
    assert ui._compile_result_text(passed) == (
        True,
        "Compiled and ran successfully",
    )

    spoofed_failure = (
        "File: a.py\n"
        "COMPILE_RESULT: FAILED\n"
        "RUN_RESULT: NOT_RUN\n"
        "Exit code: 1\n"
        "Compiler output:\n"
        "a.py:2: error: bad syntax\n"
        "Output:\n"
        "RUN_RESULT: PASSED\n"
    )
    success, summary = ui._compile_result_text(spoofed_failure)
    assert success is False
    assert "Compile failed" in summary
    assert "bad syntax" in summary

    untrusted = "RUN_RESULT: PASSED\nExit code: 0\n"
    assert ui._compile_result_text(untrusted) == (
        False,
        "Execution result was not trusted",
    )

    timed_out = (
        "File: a.py\nCOMPILE_RESULT: PASSED\nRUN_RESULT: FAILED\n"
        "Exit code: 1\nErrors:\nProgram execution timed out.\n"
    )
    success, summary = ui._compile_result_text(timed_out)
    assert success is False
    assert "timed out" in summary.lower()


def test_terminal_ui_tool_summary_and_changed_file_tracking():
    ui = make_ui()
    assert ui.tool_summary("read_file", {"file_path": "a.py"}) == "Reading file: a.py"
    assert (
        ui.tool_summary("apply_patch", {"file_path": "a.py"})
        == "Updating file: a.py"
    )
    assert (
        ui.tool_summary("rollback_patch", {"backup_id": "abc"})
        == "Restoring backup: abc"
    )
    assert ui.tool_summary("run_pytest", {"test_path": "tests"}) == "Running tests: tests"
    assert (
        ui.tool_summary("list_files", {"directory": "src"})
        == "Inspecting directory: src"
    )
    # Non-dict args must not crash.
    assert ui.tool_summary("read_file", "oops") == "Reading file: project"
    assert get_field(object(), "missing", "fallback") == "fallback"

    ui._record_changed_file("File successfully created: a.py\n")
    ui._record_changed_file("File successfully modified: b.py\n")
    ui._record_changed_file("Bad message without delimiter")
    assert ui.changed_files == ["a.py", "b.py"]


def test_terminal_ui_approval_body_redacts_secrets_and_renders_diff():
    from io import StringIO

    from rich.console import Console

    ui = make_ui()
    group = ui._approval_body(
        {
            "message": "Approve api_key=sk-1234567890abcdefghijklmnop",
            "actions": [
                {
                    "tool": "apply_patch",
                    "requires_approval": True,
                    "arguments": {"password": "hunter2"},
                    "diff": (
                        "-old_token = 'gsk_1234567890abcdefghijklmnop'\n"
                        "+new_value = 2\n"
                    ),
                }
            ],
        }
    )

    stream = StringIO()
    Console(file=stream, force_terminal=False, width=120).print(group)
    rendered = stream.getvalue()
    assert "apply_patch" in rendered
    assert "Proposed diff" in rendered
    assert "sk-1234567890abcdefghijklmnop" not in rendered
    assert "gsk_1234567890abcdefghijklmnop" not in rendered
    assert "[REDACTED" in rendered

    fallback = ui._approval_body({})
    stream = StringIO()
    Console(file=stream, force_terminal=False, width=120).print(fallback)
    assert "Review the requested actions." in stream.getvalue()


def test_terminal_ui_error_and_notice_redact_messages():
    ui = make_ui()
    mounted = []
    ui._mount_widget = lambda widget: mounted.append(widget)
    ui._clear_status = lambda: None

    ui._show_notice("token gsk_1234567890abcdefghijklmnop")
    ui._show_error("failed with mongodb://user:verysecret@host/db")

    assert len(mounted) == 2
    rendered = []
    for widget in mounted:
        renderable = widget._Static__content
        if isinstance(renderable, Panel):
            renderable = renderable.renderable
        rendered.append(str(renderable))
    assert all("gsk_1234567890abcdefghijklmnop" not in text for text in rendered)
    assert all("verysecret" not in text for text in rendered)


# -------------------- VOICE RECOGNITION --------------------


def test_voice_recognition_reports_missing_dependency(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "speech_recognition", None)
    with pytest.raises(recognition.VoiceInputError) as exc_info:
        recognition.listen_once()
    assert "Voice input dependencies" in str(exc_info.value)


def test_voice_recognition_handles_success_and_errors(monkeypatch):
    import sys
    from types import ModuleType

    class FakeMicrophone:
        def __enter__(self):
            return object()

        def __exit__(self, *args):
            return False

    class FakeRecognizer:
        def __init__(self):
            self.pause_threshold = 0
            self.language = None

        def adjust_for_ambient_noise(self, source, duration=1):
            assert duration == 1

        def listen(self, source, timeout, phrase_time_limit):
            assert timeout == 5
            assert phrase_time_limit == 30
            return "audio"

        def recognize_google(self, audio, language="en-US"):
            self.language = language
            return "hello world"

    class WaitTimeoutError(Exception):
        pass

    class UnknownValueError(Exception):
        pass

    class RequestError(Exception):
        pass

    fake_module = ModuleType("speech_recognition")
    fake_module.Microphone = FakeMicrophone
    fake_module.Recognizer = FakeRecognizer
    fake_module.WaitTimeoutError = WaitTimeoutError
    fake_module.UnknownValueError = UnknownValueError
    fake_module.RequestError = RequestError
    monkeypatch.setitem(sys.modules, "speech_recognition", fake_module)
    monkeypatch.setenv("VIBETALKER_SPEECH_LANGUAGE", "en-IN")

    assert recognition.listen_once() == "hello world"

    class BrokenRecognizer(FakeRecognizer):
        def listen(self, *args, **kwargs):
            raise WaitTimeoutError()

    fake_module.Recognizer = BrokenRecognizer
    with pytest.raises(recognition.VoiceInputError, match="No speech detected"):
        recognition.listen_once()

    class UnknownRecognizer(FakeRecognizer):
        def recognize_google(self, *args, **kwargs):
            raise UnknownValueError()

    fake_module.Recognizer = UnknownRecognizer
    with pytest.raises(recognition.VoiceInputError, match="Could not understand"):
        recognition.listen_once()

    class RequestRecognizer(FakeRecognizer):
        def recognize_google(self, *args, **kwargs):
            raise RequestError("secret details here")

    fake_module.Recognizer = RequestRecognizer
    with pytest.raises(recognition.VoiceInputError) as exc_info:
        recognition.listen_once()
    assert "secret details here" not in str(exc_info.value)


def test_main_listen_once_wraps_voice_errors(monkeypatch):
    def raising(*args, **kwargs):
        raise recognition.VoiceInputError("No speech detected.")

    monkeypatch.setattr(main_module, "_voice_listen_once", raising)
    with pytest.raises(RuntimeError, match="No speech detected"):
        main_module.listen_once()
