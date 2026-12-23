"""Optional microphone speech recognition (lazy imports, thread-safe)."""

from __future__ import annotations

import os


class VoiceInputError(RuntimeError):
    """Raised with an actionable, secret-free voice input message."""


def listen_once(language: str | None = None) -> str:
    """Record one phrase and return the recognized transcript."""

    language = (
        language
        or os.getenv("VIBETALKER_SPEECH_LANGUAGE", "en-IN")
    )

    try:
        import speech_recognition as sr
    except ImportError as exc:
        raise VoiceInputError(
            "Voice input dependencies are not installed. Install the "
            "optional voice requirements (SpeechRecognition and PyAudio)."
        ) from exc

    try:
        recognizer = sr.Recognizer()
        try:
            microphone = sr.Microphone()
        except (AttributeError, OSError, ImportError) as exc:
            raise VoiceInputError(
                "Microphone input is unavailable. Check that PyAudio and an "
                "audio input device are installed."
            ) from exc

        with microphone as source:
            recognizer.adjust_for_ambient_noise(source, duration=1)
            recognizer.pause_threshold = 2
            audio = recognizer.listen(
                source,
                timeout=5,
                phrase_time_limit=30,
            )

        return recognizer.recognize_google(audio, language=language)

    except VoiceInputError:
        raise
    except sr.WaitTimeoutError as exc:
        raise VoiceInputError("No speech detected.") from exc
    except sr.UnknownValueError as exc:
        raise VoiceInputError("Could not understand what was said.") from exc
    except sr.RequestError as exc:
        raise VoiceInputError(
            "Speech recognition service request failed."
        ) from exc
    except OSError as exc:
        raise VoiceInputError(
            "Microphone input failed. Check your audio device."
        ) from exc
