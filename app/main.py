import json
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
# VOICE INPUT WITH TRANSCRIPT CONFIRMATION
# ==========================================================

def get_confirmed_voice_input():

    while True:

        try:

            with sr.Microphone() as source:

                print("\nListening...")

                r.adjust_for_ambient_noise(
                    source,
                    duration=1
                )

                r.pause_threshold = 2

                audio = r.listen(
                    source,
                    timeout=5,
                    phrase_time_limit=30
                )

            print("Recognizing speech...")

            transcript = r.recognize_google(
                audio,
                language="en-IN"
            )

        except sr.WaitTimeoutError:

            print("\nNo speech detected.")

            retry = input(
                "[1] Record again\n"
                "[2] Return to main menu\n"
                "Choose: "
            ).strip()

            if retry == "1":
                continue

            return None

        except sr.UnknownValueError:

            print("\nSorry, I couldn't understand what you said.")

            retry = input(
                "[1] Record again\n"
                "[2] Return to main menu\n"
                "Choose: "
            ).strip()

            if retry == "1":
                continue

            return None

        except sr.RequestError as exc:

            print(f"\nSpeech recognition error: {exc}")

            retry = input(
                "[1] Try again\n"
                "[2] Return to main menu\n"
                "Choose: "
            ).strip()

            if retry == "1":
                continue

            return None

        except OSError as exc:

            print(f"\nMicrophone error: {exc}")
            return None

        # Display the transcript once for confirmation.
        print("\n" + "=" * 55)
        print("VIBETALKER - SPEECH RECOGNITION")
        print("=" * 55)

        print(f"\nYou said:\n{transcript}")

        print("\n" + "-" * 55)
        print("What would you like to do?")
        print("1. Go ahead")
        print("2. Record again")
        print("3. Return to main menu")

        choice = input("\nChoose (1/2/3): ").strip()

        if choice == "1":

            return transcript

        elif choice == "2":

            print("\nRecording again...")
            continue

        elif choice == "3":

            return None

        else:

            print("Invalid choice. Returning to confirmation.")


# ==========================================================
# MAIN INPUT MENU
# ==========================================================

def get_user_query():

    while True:

        print("\n" + "=" * 55)
        print("              VIBETALKER")
        print("=" * 55)

        print("\nSelect input method:")
        print("1. Write the query")
        print("2. Speak")
        print("3. Exit")

        choice = input("\nEnter your choice (1/2/3): ").strip()

        if choice == "1":

            query = input("\nWrite your query: ").strip()

            if query:
                return query

            print("Query cannot be empty.")

        elif choice == "2":

            query = get_confirmed_voice_input()

            if query:
                return query

            print("\nReturning to main menu.")

        elif choice == "3":

            return None

        else:

            print("Invalid choice. Please select 1, 2 or 3.")


# ==========================================================
# HUMAN APPROVAL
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
    langfuse_client=None,
    langfuse_handler=None,
    ui=None,
):

    if ui is None:
        ui = VibeTerminal()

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

        for interrupt_event in interrupts:

            payload = getattr(
                interrupt_event,
                "value",
                interrupt_event,
            )

            ui.show_approval(payload)

        choice = ui.ask_approval()

        decision = (
            "approve"
            if choice in {"y", "yes"}
            else "reject"
        )

        ui.console.print(
            f"\n[bold]Decision:[/] {decision.upper()}"
        )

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
# MAIN APPLICATION LOOP
# ==========================================================


def main():

    langfuse_client = None
    langfuse_handler = None

    ui = VibeTerminal()

    ui.banner()

    langfuse_client, langfuse_handler = initialize_langfuse()

    try:

        with MongoDBSaver.from_conn_string(MONGODB_URI) as checkpointer:

            graph = create_chat_graph(
                checkpointer=checkpointer
            )

            if langfuse_handler:
                ui.console.print(
                    "[green]✓ Langfuse tracing enabled[/green]"
                )
            else:
                ui.console.print(
                    "[yellow]Langfuse tracing disabled[/yellow]"
                )

            while True:

                query = get_user_query()

                if query is None:

                    ui.console.print(
                        "\n[bold cyan]VibeTalker shutting down. Goodbye![/bold cyan]"
                    )
                    break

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

                    # Display task summary and final response.
                    ui.show_summary()

                    if final_response:

                        ui.show_final_response(final_response)

                        ui.console.print(
                            "\n[dim]Speaking final response...[/dim]"
                        )

                        speak_text(
                            text=final_response,
                            reference_text=query,
                        )

                    else:

                        ui.show_error(
                            "No final assistant response was returned."
                        )

                except KeyboardInterrupt:

                    ui.stop_status()

                    ui.console.print(
                        "\n[yellow]Task interrupted by user.[/yellow]"
                    )

                    continue

                except Exception as exc:

                    ui.show_error(
                        f"{type(exc).__name__}: {exc}"
                    )

                    continue

                ui.console.print(
                    "\n[bold green]✓ Ready for the next request.[/bold green]"
                )

    finally:

        ui.stop_status()
        flush_langfuse(langfuse_client)



if __name__ == "__main__":
    main()