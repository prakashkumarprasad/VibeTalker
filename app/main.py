import speech_recognition as sr

from langgraph.checkpoint.mongodb import MongoDBSaver
from .graph import create_chat_graph
from .config import MONGODB_URI


r = sr.Recognizer()
m = sr.Microphone()

config = {
    "configurable": {
        "thread_id": "1"
    }
}


def main():

    with MongoDBSaver.from_conn_string(MONGODB_URI) as checkpointer:

        graph = create_chat_graph(
            checkpointer=checkpointer
        )

        with m as source:

            r.adjust_for_ambient_noise(source, duration=1)
            r.pause_threshold = 2

            print("Say something!")

            audio = r.listen(
                source,
                timeout=5,
                phrase_time_limit=20
            )

        print("Recognizing speech...")

        try:
            with m as source:
                r.adjust_for_ambient_noise(source, duration=1)
                r.pause_threshold = 2

                print("Say something!")

                audio = r.listen(
                    source,
                    timeout=5,
                    phrase_time_limit=20
                )

            value = r.recognize_google(audio, language="en-IN")

        except sr.WaitTimeoutError:
            print("No speech detected.")
            return

        except sr.UnknownValueError:
            print("Sorry, I couldn't understand you.")
            return

        except sr.RequestError as e:
            print(f"Speech recognition error: {e}")
            return

        print("You said:", value)

        for event in graph.stream(
            {"messages": [{"role": "user", "content": value}]},
            config,
            stream_mode="values"
        ):

            if "messages" in event:

                messages = event["messages"]

                if messages and messages[-1].type == "ai":
                    messages[-1].pretty_print()


if __name__ == "__main__":
    main()