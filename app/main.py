import speech_recognition as sr

from langgraph.checkpoint.mongodb import MongoDBSaver
from langgraph.types import Command

from .graph import create_chat_graph
from .config import MONGODB_URI

from .observability.tracing import (
    initialize_langfuse,
    stream_graph_with_tracing,
    flush_langfuse,
)

from .terminal_ui import VibeTerminal

from .tts import speak_text


r = sr.Recognizer()

config = {
    "configurable": {
        "thread_id": "phase4-tool-policy-clean-01"
    }
}


# ==========================================================
# VOICE INPUT
# ==========================================================

def listen_once():
    """Record one phrase and return the recognized transcript."""

    try:
        with sr.Microphone() as source:
            r.adjust_for_ambient_noise(source, duration=1)
            r.pause_threshold = 2
            audio = r.listen(
                source,
                timeout=5,
                phrase_time_limit=30
            )

        return r.recognize_google(audio, language="en-IN")

    except sr.WaitTimeoutError:
        raise RuntimeError("No speech detected.")

    except sr.UnknownValueError:
        raise RuntimeError("Could not understand what was said.")

    except sr.RequestError as exc:
        raise RuntimeError(f"Speech recognition error: {exc}")

    except OSError as exc:
        raise RuntimeError(f"Microphone error: {exc}")


def handle_voice(ui):
    try:
        ui.set_status("Listening...")
        transcript = listen_once()
        ui.set_input_text(transcript)
        ui.show_notice(
            "Transcript loaded. Edit it if needed and press Enter to send."
        )
    except Exception as exc:
        ui.show_error(str(exc))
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
):

    # Reset data from the previous task.
    ui.reset_task()

    # Display the user's actual request.
    ui.show_request(query)

    # Get the current conversation state.
    snapshot = graph.get_state(config)

    previous_messages = (
        snapshot.values.get("messages", [])
        if snapshot and snapshot.values
        else []
    )

    message_count = len(previous_messages)

    try:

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
        )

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

        ui.stop_status()
        ui.show_error(
            f"{type(exc).__name__}: {exc}"
        )


# ==========================================================
# MAIN APPLICATION
# ==========================================================

def main():

    langfuse_client, langfuse_handler = initialize_langfuse()

    try:

        with MongoDBSaver.from_conn_string(MONGODB_URI) as checkpointer:

            graph = create_chat_graph(
                checkpointer=checkpointer
            )

            def task_handler(query, ui):
                execute_task(
                    graph=graph,
                    query=query,
                    config=config,
                    langfuse_client=langfuse_client,
                    langfuse_handler=langfuse_handler,
                    ui=ui,
                )

            app = VibeTerminal(
                task_handler=task_handler,
                voice_handler=handle_voice,
                tracing_enabled=langfuse_handler is not None,
            )

            app.run()

    finally:

        flush_langfuse(langfuse_client)


if __name__ == "__main__":
    main()
