
import speech_recognition as sr

from langgraph.checkpoint.mongodb import MongoDBSaver
from .graph import create_chat_graph
from .config import MONGODB_URI


r = sr.Recognizer()
m = sr.Microphone()

config = {
    "configurable": {
        "thread_id": "phase2-calculator-03"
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

        for event in graph.stream(
            {"messages": [{"role": "user", "content": value}]},
            config,
            stream_mode="values"
        ):

            messages = event.get("messages", [])

            # Display only newly added messages.
            for message in messages[last_message_count:]:
                message.pretty_print()

            last_message_count = len(messages)


if __name__ == "__main__":
    main()
