"""VibeTalker application entry point."""

from __future__ import annotations

import argparse
import logging
import sys
import uuid

from langgraph.types import Command

from .cancellation import CancellationToken, cancellation_scope
from .config import ConfigurationError, load_runtime_settings
from .graph import create_chat_graph
from .observability.logging import configure_logging, log_context
from .observability.redaction import redact_sensitive_text
from .observability.tracing import (
    initialize_langfuse,
    stream_graph_with_tracing,
    flush_langfuse,
    shutdown_langfuse,
)
from .session import (
    MongoSessionStore,
    SessionBusy,
    SessionError,
    SessionLockRegistry,
)
from .terminal_ui import VibeTerminal
from .tts import speak_text
from .voice.recognition import VoiceInputError
from .voice.recognition import listen_once as _voice_listen_once


logger = logging.getLogger(__name__)

# Per-thread single-writer guard for direct execute_task callers/tests.
SESSION_LOCKS = SessionLockRegistry()


# ==========================================================
# VOICE INPUT
# ==========================================================

def listen_once(language: str | None = None):
    """Record one phrase and return the recognized transcript."""

    try:
        return _voice_listen_once(language=language)
    except VoiceInputError as exc:
        raise RuntimeError(str(exc)) from exc


def handle_voice(ui):
    try:
        ui.set_status("Listening...")
        transcript = listen_once()
        ui.set_input_text(transcript)
        ui.show_notice(
            "Transcript loaded. Edit it if needed and press Enter to send."
        )
    except Exception as exc:
        ui.show_error(
            redact_sensitive_text(str(exc))
        )
    finally:
        ui.stop_status()


# ==========================================================
# GRAPH STREAMING
# ==========================================================

def run_graph_with_activity(
    graph,
    payload,
    config,
    langfuse_client,
    langfuse_handler,
    ui,
    run_name,
):
    """
    Stream LangGraph events and render live terminal activity.
    Preserve state and interrupt information for approval handling.
    """

    latest_state = {}
    interrupts = None

    try:

        for part in stream_graph_with_tracing(
            graph=graph,
            payload=payload,
            config=config,
            client=langfuse_client,
            handler=langfuse_handler,
            run_name=run_name,
        ):

            ui.handle_stream_part(part)

            event_type = part.get("type")
            data = part.get("data", {})

            if event_type == "values":

                if isinstance(data, dict):
                    latest_state = dict(data)

                # LangGraph v2 exposes interrupt metadata here.
                chunk_interrupts = part.get("interrupts")

                if chunk_interrupts:
                    interrupts = chunk_interrupts

            elif event_type == "updates":

                if isinstance(data, dict):

                    for node_update in data.values():

                        if isinstance(node_update, dict):

                            node_interrupts = node_update.get(
                                "__interrupt__"
                            )

                            if node_interrupts:
                                interrupts = node_interrupts

            elif event_type == "tasks":

                if isinstance(data, dict):

                    task_interrupts = data.get("interrupts")

                    if task_interrupts:
                        interrupts = task_interrupts

    finally:
        # Never leave a spinner running after completion or interruption.
        ui.stop_status()

    # Recover checkpointed state after execution.
    snapshot = graph.get_state(config)

    if snapshot and snapshot.values:

        if not latest_state:
            latest_state = dict(snapshot.values)

        # Check persisted task interrupts as a fallback.
        if not interrupts:

            for task in snapshot.tasks:

                task_interrupts = getattr(
                    task,
                    "interrupts",
                    (),
                )

                if task_interrupts:
                    interrupts = task_interrupts
                    break

    if interrupts:
        latest_state["__interrupt__"] = interrupts

    return latest_state


def invoke_with_approval(
    graph,
    inputs,
    config,
    langfuse_client,
    langfuse_handler,
    ui,
    token: CancellationToken | None = None,
):

    # Initial execution.
    result = run_graph_with_activity(
        graph=graph,
        payload=inputs,
        config=config,
        langfuse_client=langfuse_client,
        langfuse_handler=langfuse_handler,
        ui=ui,
        run_name="vibetalker-task",
    )

    # Handle approval interrupts.
    while result.get("__interrupt__"):

        interrupts = result["__interrupt__"]

        payload = None

        for interrupt_event in interrupts:

            payload = getattr(
                interrupt_event,
                "value",
                interrupt_event,
            )

        if token is not None and token.is_cancelled():
            decision = "reject"
        else:
            decision = ui.request_approval(payload)

        if getattr(ui, "is_quitting", False):
            raise KeyboardInterrupt

        # Resume the same MongoDB checkpoint/thread.
        result = run_graph_with_activity(
            graph=graph,
            payload=Command(
                resume={"decision": decision}
            ),
            config=config,
            langfuse_client=langfuse_client,
            langfuse_handler=langfuse_handler,
            ui=ui,
            run_name="vibetalker-approval-resume",
        )

    return result


# ==========================================================
# EXTRACT FINAL ASSISTANT RESPONSE
# ==========================================================

def get_message_text(content):

    if isinstance(content, str):
        return content

    if isinstance(content, list):

        text_parts = []

        for item in content:

            if isinstance(item, str):
                text_parts.append(item)

            elif isinstance(item, dict):

                if item.get("type") == "text":
                    text_parts.append(
                        item.get("text", "")
                    )

        return "\n".join(text_parts)

    return ""


def get_final_assistant_response(messages):

    # Find the last assistant message without pending tool calls.
    for message in reversed(messages):

        if getattr(message, "type", None) != "ai":
            continue

        if getattr(message, "tool_calls", None):
            continue

        response = get_message_text(
            getattr(message, "content", "")
        )

        if response.strip():
            return response

    return ""


# ==========================================================
# TASK EXECUTION
# ==========================================================

def execute_task(
    graph,
    query,
    config,
    langfuse_client,
    langfuse_handler,
    ui,
    *,
    locks: SessionLockRegistry | None = None,
    session_store: MongoSessionStore | None = None,
    token: CancellationToken | None = None,
):

    # Reset data from the previous task.
    ui.reset_task()

    # Display the user's actual request.
    ui.show_request(query)

    thread_id = (
        (config or {}).get("configurable", {}) or {}
    ).get("thread_id", "")

    if not thread_id:
        ui.show_error(
            "No conversation thread ID was configured; refusing to run."
        )
        return

    registry = locks or SESSION_LOCKS
    correlation_id = uuid.uuid4().hex
    lock_context = registry.acquire(str(thread_id))

    try:
        with lock_context, log_context(
            correlation_id=correlation_id,
            session_id=str(thread_id),
        ):
            _execute_task_locked(
                graph=graph,
                query=query,
                config=config,
                langfuse_client=langfuse_client,
                langfuse_handler=langfuse_handler,
                ui=ui,
                active_token=(
                    token
                    or getattr(ui, "cancellation_token", None)
                    or CancellationToken()
                ),
                session_store=session_store,
                thread_id=str(thread_id),
            )
    except SessionBusy as exc:
        ui.stop_status()
        ui.show_error(str(exc))
        return


def _execute_task_locked(
    *,
    graph,
    query,
    config,
    langfuse_client,
    langfuse_handler,
    ui,
    active_token: CancellationToken,
    session_store: MongoSessionStore | None,
    thread_id: str,
) -> None:
    try:

        with cancellation_scope(active_token):

            # Get the current conversation state.
            snapshot = graph.get_state(config)

            previous_messages = (
                snapshot.values.get("messages", [])
                if snapshot and snapshot.values
                else []
            )

            message_count = len(previous_messages)

            result = invoke_with_approval(
                graph=graph,
                inputs={
                    "messages": [
                        {
                            "role": "user",
                            "content": query,
                        }
                    ]
                },
                config=config,
                langfuse_client=langfuse_client,
                langfuse_handler=langfuse_handler,
                ui=ui,
                token=active_token,
            )

            if active_token.is_cancelled():
                ui.stop_status()
                ui.show_notice("Task cancelled by user.")
                return

            # Get messages generated during this request.
            all_messages = result.get("messages", [])

            new_messages = all_messages[message_count:]

            # Extract the last assistant response.
            final_response = get_final_assistant_response(
                new_messages
            )

            ui.show_summary()

            if final_response:

                ui.show_final_response(final_response)

                speak_text(
                    text=final_response,
                    reference_text=query,
                    on_status=ui.set_status,
                    token=active_token,
                )

                ui.stop_status()

            else:

                ui.show_error(
                    "No final assistant response was returned."
                )

    except KeyboardInterrupt:

        ui.stop_status()
        ui.show_notice("Task interrupted by user.")

    except Exception as exc:

        logger.exception("Task execution failed")
        ui.stop_status()
        ui.show_error(
            redact_sensitive_text(
                f"{type(exc).__name__}: {exc}"
            )
        )

    finally:
        if session_store is not None:
            try:
                session_store.touch_session(thread_id)
            except Exception:
                logger.warning(
                    "Could not update session timestamp.",
                    exc_info=True,
                )


# ==========================================================
# MAIN APPLICATION
# ==========================================================

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibetalker",
        description="VibeTalker: isolated AI coding assistant.",
    )
    parser.add_argument(
        "--resume",
        metavar="THREAD_ID",
        help="Resume an existing conversation thread owned by this user/workspace.",
    )
    parser.add_argument(
        "--continue-latest",
        action="store_true",
        help="Resume the most recent session for this user/workspace.",
    )
    parser.add_argument(
        "--list-sessions",
        action="store_true",
        help="List recent sessions for this user/workspace and exit.",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validate configuration (including required secrets) and exit.",
    )
    return parser


def main(argv=None):

    configure_logging()

    args = _build_parser().parse_args(argv)

    try:
        settings = load_runtime_settings(require_secrets=True)
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    if args.check_config:
        print("Configuration OK.")
        return 0

    try:
        from .guardrails.backup import cleanup_old_backups

        cleanup_old_backups()
    except Exception:
        logger.warning("Backup cleanup failed", exc_info=True)

    try:
        store = MongoSessionStore(settings).connect()
    except SessionError as exc:
        message = redact_sensitive_text(str(exc))
        print(f"MongoDB error: {message}", file=sys.stderr)
        return 1

    app = None
    langfuse_client = None

    try:
        if args.list_sessions:
            sessions = store.list_sessions()
            if not sessions:
                print("No sessions found for this user/workspace.")
            for info in sessions:
                print(
                    f"{info.thread_id}  updated="
                    f"{info.updated_at.isoformat()}  "
                    f"workspace={info.project_root}"
                )
            return 0

        if args.resume:
            info = store.resume_session(args.resume)
        elif args.continue_latest:
            latest = store.latest_session()
            if latest is None:
                print(
                    "No previous session was found for this user/workspace.",
                    file=sys.stderr,
                )
                return 1
            info = store.resume_session(latest.thread_id)
        else:
            info = store.create_session()

        langfuse_client, langfuse_handler = initialize_langfuse()

        graph = create_chat_graph(
            checkpointer=store.checkpointer
        )

        config = {
            "configurable": {
                "thread_id": info.thread_id
            }
        }

        locks = SessionLockRegistry()

        def task_handler(query, ui):
            execute_task(
                graph=graph,
                query=query,
                config=config,
                langfuse_client=langfuse_client,
                langfuse_handler=langfuse_handler,
                ui=ui,
                locks=locks,
                session_store=store,
            )

        app = VibeTerminal(
            task_handler=task_handler,
            voice_handler=handle_voice,
            tracing_enabled=langfuse_handler is not None,
            session_id=info.thread_id,
        )

        app.run()
        return 0

    except SessionError as exc:
        print(
            "Session error: " + redact_sensitive_text(str(exc)),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        logger.exception("Application failed")
        print(
            "Application error: "
            + redact_sensitive_text(f"{type(exc).__name__}: {exc}"),
            file=sys.stderr,
        )
        return 1
    finally:
        if app is not None:
            try:
                app.cancel_active_work()
            except Exception:
                pass
        shutdown_langfuse(langfuse_client)
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
