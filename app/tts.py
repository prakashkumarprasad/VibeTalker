"""Local Piper TTS with lazy optional imports and cross-platform playback.

Heavy/optional dependencies (``piper_tts``, ``langdetect``) are imported only
when speech is actually requested so the rest of VibeTalker can run without
them. Audio playback is delegated to :mod:`app.voice.playback`, which supports
Windows (winsound) and macOS/Linux command line players.
"""

import re
import tempfile
import wave
from functools import lru_cache
from pathlib import Path

from .cancellation import CancellationToken
from .config import PIPER_MODEL_DIR, TTS_ENABLED
from .observability.redaction import redact_sensitive_text
from .voice.playback import (
    PlaybackUnavailable,
    play_audio_file,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Kept as a module variable so tests/configuration can override it.
PIPER_MODEL_DIR = Path(PIPER_MODEL_DIR)

# Spoken answers are capped to keep playback short (about 30 seconds).
MAX_SPEECH_SECONDS = 30
MAX_SPEECH_WORDS = 70


# Supported voice models.
VOICE_MODELS = {
    "en": "en_US-lessac-medium",
    "hi": "hi_IN-pratham-medium",
}


def limit_speech_text(text: str, max_words: int = MAX_SPEECH_WORDS) -> str:
    """Shorten text so spoken playback stays around 30 seconds."""

    words = text.split()

    if len(words) <= max_words:
        return text

    shortened = " ".join(words[:max_words]).rstrip(",;:-")

    if not shortened.endswith((".", "!", "?")):
        shortened += "."

    return shortened


def trim_wav_file(path: Path, max_seconds: int = MAX_SPEECH_SECONDS) -> None:
    """Cut a WAV file to at most max_seconds of audio."""

    with wave.open(str(path), "rb") as wav_file:
        params = wav_file.getparams()

        max_frames = params.framerate * max_seconds

        if params.nframes <= max_frames:
            return

        frames = wav_file.readframes(max_frames)

    with wave.open(str(path), "wb") as trimmed_file:
        trimmed_file.setparams(params)
        trimmed_file.writeframes(frames)


def clean_text_for_speech(text: str) -> str:
    """
    Remove Markdown formatting and code blocks
    before converting the response to speech.
    """

    if not isinstance(text, str):
        return ""

    # Replace complete code blocks instead of reading code aloud.
    text = re.sub(
        r"```.*?```",
        " Code block omitted. ",
        text,
        flags=re.DOTALL
    )

    # Preserve link labels but remove their URLs.
    text = re.sub(
        r"\[([^\]]+)\]\([^)]+\)",
        r"\1",
        text
    )

    # Remove standalone URLs.
    text = re.sub(
        r"https?://\S+",
        "",
        text
    )

    # Remove Markdown heading symbols.
    text = re.sub(
        r"(?m)^\s{0,3}#{1,6}\s*",
        "",
        text
    )

    # Remove inline code delimiters.
    text = text.replace("`", "")

    # Remove common Markdown emphasis characters.
    text = re.sub(r"[*_~]", "", text)

    # Normalize whitespace.
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def detect_supported_language(
    text: str,
) -> str | None:
    """
    Detect the language when a matching Piper voice exists.
    """

    if not text or not text.strip():
        return None

    # Hindi written in Devanagari.
    if any("\u0900" <= char <= "\u097F" for char in text):
        return "hi"

    try:
        from langdetect import DetectorFactory, detect
    except ImportError:
        return None

    try:
        DetectorFactory.seed = 0
        language = detect(text)

        if language in VOICE_MODELS:
            return language

    except Exception:
        pass

    return None


def select_voice_language(
    response_text: str,
    original_query: str,
) -> str:
    """
    Prefer the language of the response.
    Use the original query as a fallback.
    """

    language = detect_supported_language(response_text)

    if language:
        return language

    language = detect_supported_language(original_query)

    if language:
        return language

    # English fallback for unsupported languages.
    return "en"


@lru_cache(maxsize=4)
def load_voice(model_name: str):
    """
    Load a Piper model once and reuse it.
    """

    model_path = (
        PIPER_MODEL_DIR / f"{model_name}.onnx"
    )

    config_path = (
        PIPER_MODEL_DIR / f"{model_name}.onnx.json"
    )

    if not model_path.is_file():
        raise FileNotFoundError(
            f"Piper voice model not found: {model_path}"
        )

    if not config_path.is_file():
        raise FileNotFoundError(
            f"Piper voice configuration not found: {config_path}"
        )

    try:
        from piper_tts import PiperVoice
    except ImportError as exc:
        raise RuntimeError(
            "Piper TTS is not installed. Install the optional voice "
            "dependencies to enable speech output."
        ) from exc

    return PiperVoice.load(str(model_path))


def _safe_notify(notify, message: str) -> None:
    try:
        notify(message)
    except Exception:
        pass


def speak_text(
    text: str,
    reference_text: str = "",
    on_status=None,
    *,
    token: CancellationToken | None = None,
    backend_name: str | None = None,
    max_seconds: int = MAX_SPEECH_SECONDS,
) -> bool:
    """
    Convert the final VibeTalker response to speech and play it.

    Uses local Piper TTS and a cross-platform playback backend. Returns True
    only when playback completed successfully. Supports cooperative
    cancellation through ``token`` and always removes temporary audio.
    """

    notify = on_status or print

    if not TTS_ENABLED:
        _safe_notify(notify, "Speech output is disabled.")
        return False

    if token is not None and token.is_cancelled():
        return False

    speech_text = clean_text_for_speech(text)

    if not speech_text:
        _safe_notify(notify, "No readable text available for speech.")
        return False

    speech_text = limit_speech_text(speech_text)

    language = select_voice_language(
        response_text=speech_text,
        original_query=reference_text,
    )

    model_name = VOICE_MODELS[language]

    audio_path = None

    try:

        _safe_notify(notify, "Speaking final response...")

        if token is not None and token.is_cancelled():
            return False

        voice = load_voice(model_name)

        # Create a temporary WAV file.
        with tempfile.NamedTemporaryFile(
            suffix=".wav",
            delete=False
        ) as temp_file:
            audio_path = Path(temp_file.name)

        # Generate speech.
        with wave.open(str(audio_path), "wb") as wav_file:

            voice.synthesize_wav(
                speech_text,
                wav_file,
            )

        # Never play more than the configured audio duration.
        trim_wav_file(audio_path, max_seconds)

        if token is not None and token.is_cancelled():
            return False

        _safe_notify(notify, "Speaking response...")

        played = play_audio_file(
            audio_path,
            token=token,
            backend_name=backend_name,
            max_seconds=max_seconds,
        )

        if not played:
            if token is not None and token.is_cancelled():
                _safe_notify(notify, "Speech playback cancelled.")
            else:
                _safe_notify(notify, "Speech playback did not complete.")
            return False

        return True

    except (PlaybackUnavailable, FileNotFoundError, RuntimeError, OSError, wave.Error) as exc:

        _safe_notify(
            notify,
            "Speech generation or playback failed: "
            + redact_sensitive_text(str(exc)),
        )

        return False

    except Exception as exc:  # pragma: no cover - defensive containment

        _safe_notify(
            notify,
            "Speech generation failed: "
            + redact_sensitive_text(f"{type(exc).__name__}: {exc}"),
        )

        return False

    finally:

        # Delete temporary audio after playback.
        if audio_path and audio_path.exists():

            try:
                audio_path.unlink()
            except OSError:
                _safe_notify(
                    notify,
                    f"Could not delete temporary file: {audio_path}"
                )
