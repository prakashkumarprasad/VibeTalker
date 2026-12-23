import wave

from app.tts import (
    MAX_SPEECH_SECONDS,
    MAX_SPEECH_WORDS,
    limit_speech_text,
    trim_wav_file,
)


def test_limit_speech_text_keeps_short_text():
    text = "Fixed calc.py and all tests passed."

    assert limit_speech_text(text) == text


def test_limit_speech_text_truncates_long_text():
    text = " ".join(f"word{i}" for i in range(MAX_SPEECH_WORDS + 25))

    shortened = limit_speech_text(text)

    assert len(shortened.split()) == MAX_SPEECH_WORDS
    assert shortened.endswith(".")


def test_trim_wav_file_caps_audio_length(tmp_path):
    audio_path = tmp_path / "speech.wav"
    framerate = 100

    with wave.open(str(audio_path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(1)
        wav_file.setframerate(framerate)
        wav_file.writeframes(b"\x00" * (framerate * 60))

    trim_wav_file(audio_path, MAX_SPEECH_SECONDS)

    with wave.open(str(audio_path), "rb") as wav_file:
        assert wav_file.getnframes() == framerate * MAX_SPEECH_SECONDS
