import json
import speech_recognition as sr

from langgraph.checkpoint.mongodb import MongoDBSaver
from langgraph.types import Command

from .graph import create_chat_graph
from .config import MONGODB_URI

from .observability.tracing import (
    initialize_langfuse,
    invoke_graph_with_tracing,
    flush_langfuse,
)

from .tts import speak_text


r = sr.Recognizer()

config = {
    "configurable": {
        "thread_id": "phase3-approval-test-final"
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

def invoke_with_approval(
    graph,
    inputs,
    config,
    langfuse_client=None,
    langfuse_handler=None,
):

    # Initial graph invocation with Langfuse tracing.
    result = invoke_graph_with_tracing(
        graph=graph,
        payload=inputs,
        config=config,
        client=langfuse_client,
        handler=langfuse_handler,
        run_name="vibetalker-task",
    )

    # Handle approval requests until graph execution finishes.
    while result.get("__interrupt__"):

        interrupts = result["__interrupt__"]

        for interrupt_event in interrupts:

            payload = getattr(
                interrupt_event,
                "value",
                interrupt_event
            )

            print("\n" + "=" * 55)
            print("VIBETALKER - HUMAN APPROVAL REQUIRED")
            print("=" * 55)

            print(
                json.dumps(
                    payload,
                    indent=2,
                    ensure_ascii=False,
                    default=str
                )
            )

        choice = input(
            "\nApprove all these operations? (y/N): "
        ).strip().lower()

        decision = (
            "approve"
            if choice in {"y", "yes"}
            else "reject"
        )

        print(f"\nDecision: {decision.upper()}")

        # Resume using the same MongoDB thread.
        result = invoke_graph_with_tracing(
            graph=graph,
            payload=Command(
                resume={"decision": decision}
            ),
            config=config,
            client=langfuse_client,
            handler=langfuse_handler,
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

    langfuse_client, langfuse_handler = initialize_langfuse()

    try:

        with MongoDBSaver.from_conn_string(MONGODB_URI) as checkpointer:

            graph = create_chat_graph(
                checkpointer=checkpointer
            )

            if langfuse_handler:

                print(
                    "\n[Observability] Langfuse tracing enabled."
                )

            else:

                print(
                    "\n[Observability] Langfuse tracing disabled."
                )

            # Keep accepting queries until the user exits.
            while True:

                query = get_user_query()

                if query is None:

                    print("\nVibeTalker shutting down. Goodbye!")
                    break

                print("\n" + "=" * 55)
                print("[VibeTalker] Processing your request...")
                print("=" * 55)

                # Get existing conversation length before this task.
                snapshot = graph.get_state(config)

                previous_messages = (
                    snapshot.values.get("messages", [])
                    if snapshot and snapshot.values
                    else []
                )

                message_count = len(previous_messages)

                # Run the existing graph and approval flow.
                result = invoke_with_approval(
                    graph=graph,
                    inputs={
                        "messages": [
                            {
                                "role": "user",
                                "content": query
                            }
                        ]
                    },
                    config=config,
                    langfuse_client=langfuse_client,
                    langfuse_handler=langfuse_handler,
                )

                # Get only messages generated by this request.
                all_messages = result.get("messages", [])

                new_messages = all_messages[message_count:]

                print("\n" + "=" * 55)
                print("VIBETALKER - TASK RESULT")
                print("=" * 55)

                for message in new_messages:
                    message.pretty_print()

                # Extract the actual final assistant response.
                final_response = get_final_assistant_response(
                    new_messages
                )

                if final_response:

                    print("\n[VibeTalker] Speaking final response...\n")

                    # Convert the final response to speech.
                    speak_text(
                        text=final_response,
                        reference_text=query,
                    )

                else:

                    print(
                        "\n[VibeTalker] No final assistant response "
                        "was available for speech."
                    )

                print("\n[ VibeTalker ] Ready for the next request.")

    finally:

        flush_langfuse(langfuse_client)


if __name__ == "__main__":
    main()