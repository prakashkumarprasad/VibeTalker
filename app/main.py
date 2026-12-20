
import speech_recognition as sr

from langgraph.checkpoint.mongodb import MongoDBSaver
from .graph import create_chat_graph
from .config import MONGODB_URI
import json
from langgraph.types import Command


r = sr.Recognizer()
m = sr.Microphone()

config = {
    "configurable": {
        "thread_id": "phase3-approval-test-01"
    }
}


def get_voice_input():

    try:
        with m as source:

            r.adjust_for_ambient_noise(source, duration=1)
            r.pause_threshold = 2

            print("\nSay something!")

            audio = r.listen(
                source,
                timeout=5,
                phrase_time_limit=20
            )

        print("Recognizing speech...")

        value = r.recognize_google(
            audio,
            language="en-IN"
        )

        print("You said:", value)

        return value

    except sr.WaitTimeoutError:
        print("No speech detected.")

    except sr.UnknownValueError:
        print("Sorry, I couldn't understand you.")

    except sr.RequestError as e:
        print(f"Speech recognition error: {e}")

    return None


def main():

    with MongoDBSaver.from_conn_string(MONGODB_URI) as checkpointer:

        graph = create_chat_graph(
            checkpointer=checkpointer
        )

        value = get_voice_input()

        if not value:
            return

        print("\n[VibeTalker] Starting agent workflow...\n")

        # Initial user message is already present.
        last_message_count = 1

            # Record existing conversation length.
        snapshot = graph.get_state(config)

        previous_messages = (
            snapshot.values.get("messages", [])
            if snapshot and snapshot.values
            else []
        )

        message_count = len(previous_messages)

        print("\n[VibeTalker] Starting agent workflow...\n")

        result = invoke_with_approval(
            graph,
            {
                "messages": [
                    {
                        "role": "user",
                        "content": value
                    }
                ]
            },
            config
        )

        # Display only messages generated during this request.
        new_messages = result.get("messages", [])[message_count:]

        for message in new_messages:
            message.pretty_print()

def invoke_with_approval(graph, inputs, config):

    # Start or continue the graph.
    result = graph.invoke(
        inputs,
        config=config
    )

    # Continue handling approval requests until the graph finishes.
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

        # Resume the same paused graph execution.
        result = graph.invoke(
            Command(
                resume={"decision": decision}
            ),
            config=config
        )

    return result


if __name__ == "__main__":
    main()
