import re
import sys
import tempfile
import wave

from functools import lru_cache
from pathlib import Path

from langdetect import detect, DetectorFactory, LangDetectException

from piper_tts import PiperVoice


# Make language detection more consistent.
DetectorFactory.seed = 0

PROJECT_ROOT = Path(__file__).resolve().parents[1]

PIPER_MODEL_DIR = PROJECT_ROOT / "models" / "piper"


# Supported voice models.
VOICE_MODELS = {
    "en": "en_US-lessac-medium",
    "hi": "hi_IN-pratham-medium",
}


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
        language = detect(text)

        if language in VOICE_MODELS:
            return language

    except LangDetectException:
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

    return PiperVoice.load(str(model_path))


def speak_text(
    text: str,
    reference_text: str = "",
) -> bool:
    """
    Convert the final VibeTalker response to speech.

    Uses local Piper TTS and Windows WAV playback.
    Returns True when playback succeeds.
    """

    if sys.platform != "win32":
        print("[TTS] This playback implementation requires Windows.")
        return False

    speech_text = clean_text_for_speech(text)

    if not speech_text:
        print("[TTS] No readable text available.")
        return False

    language = select_voice_language(
        response_text=speech_text,
        original_query=reference_text,
    )

    model_name = VOICE_MODELS[language]

    audio_path = None

    try:

        print(f"[TTS] Selected language: {language}")
        print(f"[TTS] Loading voice: {model_name}")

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

        # Play audio synchronously on Windows.
        import winsound

        print("[TTS] Speaking response...")

        winsound.PlaySound(
            str(audio_path),
            winsound.SND_FILENAME,
        )

        return True

    except Exception as exc:

        print(f"[TTS] Speech generation failed: {exc}")

        return False

    finally:

        # Delete temporary audio after playback.
        if audio_path and audio_path.exists():

            try:
                audio_path.unlink()
            except OSError:
                print(
                    f"[TTS] Could not delete temporary file: {audio_path}"
                )