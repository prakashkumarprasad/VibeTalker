import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.cancellation import CancellationToken
from app.tts import (
    VOICE_MODELS,
    clean_text_for_speech,
    limit_speech_text,
    load_voice,
    select_voice_language,
    speak_text,
)
from app.voice import playback


def write_wav(path: Path, frames: int = 100, rate: int = 100) -> None:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(1)
        wav_file.setframerate(rate)
        wav_file.writeframes(b"\x00" * frames)


def test_clean_text_for_speech_removes_markdown_and_code():
    raw = (
        "# Title\n"
        "Use `value` from [docs](https://example.com/x) and https://other.test\n"
        "```python\nprint('secret')\n```\n"
        "**Done** _now_"
    )
    cleaned = clean_text_for_speech(raw)
    assert "print" not in cleaned
    assert "Code block omitted." in cleaned
    assert "https://" not in cleaned
    assert "docs" in cleaned
    assert "`" not in cleaned
    assert "**" not in cleaned
    assert clean_text_for_speech(None) == ""
    assert clean_text_for_speech("   \n\t") == ""


def test_language_selection_prefers_response_then_query_then_english(monkeypatch):
    assert select_voice_language("यह हिंदी है", "English query") == "hi"
    assert select_voice_language("hello", "यह हिंदी है") == "hi"
    monkeypatch.setattr(
        "app.tts.detect_supported_language",
        lambda text: None,
    )
    assert select_voice_language("hello", "world") == "en"


def test_load_voice_reports_missing_and_missing_dependency(tmp_path, monkeypatch):
    monkeypatch.setattr("app.tts.PIPER_MODEL_DIR", tmp_path)
    load_voice.cache_clear()
    with pytest.raises(FileNotFoundError, match="model not found"):
        load_voice("missing")

    model = "en_US-lessac-medium"
    (tmp_path / f"{model}.onnx").write_bytes(b"x")
    with pytest.raises(FileNotFoundError, match="configuration not found"):
        load_voice(model)

    (tmp_path / f"{model}.onnx.json").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "piper_tts", None)
    with pytest.raises(RuntimeError, match="Piper TTS is not installed"):
        load_voice(model)
    load_voice.cache_clear()


def test_speak_text_disabled_empty_and_cancelled(tmp_path, monkeypatch):
    statuses = []
    monkeypatch.setattr("app.tts.TTS_ENABLED", False)
    assert speak_text("hello", on_status=statuses.append) is False
    assert any("disabled" in message.lower() for message in statuses)

    monkeypatch.setattr("app.tts.TTS_ENABLED", True)
    monkeypatch.setattr(
        "app.tts.load_voice",
        lambda name: (_ for _ in ()).throw(AssertionError("must not load")),
    )
    monkeypatch.setattr(
        "app.tts.play_audio_file",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not play")),
    )
    assert speak_text("` `", on_status=lambda m: None) is False

    token = CancellationToken()
    token.cancel()
    assert speak_text("hello", token=token, on_status=lambda m: None) is False


def test_speak_text_synthesizes_trims_plays_and_cleans_temp_file(
    tmp_path, monkeypatch
):
    model = VOICE_MODELS["en"]
    monkeypatch.setattr("app.tts.VOICE_MODELS", {"en": model})
    monkeypatch.setattr("app.tts.TTS_ENABLED", True)
    played = {}

    class FakeVoice:
        def synthesize_wav(self, text, wav_file):
            wav_file.setnchannels(1)
            wav_file.setsampwidth(1)
            wav_file.setframerate(100)
            wav_file.writeframes(b"\x00" * 6000)  # 60 seconds

    monkeypatch.setattr("app.tts.load_voice", lambda name: FakeVoice())

    def fake_play(path, *, token=None, backend_name=None, max_seconds=30):
        played["path"] = path
        assert path.exists()
        with wave.open(str(path), "rb") as wav_file:
            played["frames"] = wav_file.getnframes()
        return True

    monkeypatch.setattr("app.tts.play_audio_file", fake_play)
    statuses = []
    assert speak_text("Hello there", on_status=statuses.append) is True
    assert played["frames"] == 100 * 30
    assert not played["path"].exists()
    assert "Speaking final response..." in statuses


def test_speak_text_returns_false_when_playback_cancelled_and_redacts_errors(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("app.tts.TTS_ENABLED", True)
    monkeypatch.setattr(
        "app.tts.VOICE_MODELS",
        {"en": "en_US-lessac-medium"},
    )

    class FakeVoice:
        def synthesize_wav(self, text, wav_file):
            wav_file.setnchannels(1)
            wav_file.setsampwidth(1)
            wav_file.setframerate(100)
            wav_file.writeframes(b"\x00" * 100)

    monkeypatch.setattr("app.tts.load_voice", lambda name: FakeVoice())
    token = CancellationToken()
    created_paths = []

    def fake_play(path, **kwargs):
        created_paths.append(path)
        token.cancel()
        return False

    monkeypatch.setattr("app.tts.play_audio_file", fake_play)
    statuses = []
    assert (
        speak_text("Hello", token=token, on_status=statuses.append) is False
    )
    assert any("cancelled" in message.lower() for message in statuses)
    assert all(not path.exists() for path in created_paths)

    def failing_voice(name):
        raise RuntimeError("synthesis failed with gsk_1234567890abcdefghijklmnop")

    monkeypatch.setattr("app.tts.load_voice", failing_voice)
    statuses = []
    assert speak_text("Hello", on_status=statuses.append) is False
    joined = " ".join(statuses)
    assert "gsk_1234567890abcdefghijklmnop" not in joined
    assert "failed" in joined.lower()


# -------------------- CROSS-PLATFORM PLAYBACK --------------------


def test_build_playback_backend_validation(monkeypatch):
    with pytest.raises(playback.PlaybackUnavailable, match="Unknown playback backend"):
        playback.build_playback_backend("bogus")

    monkeypatch.setattr("app.voice.playback.shutil.which", lambda name: None)
    with pytest.raises(playback.PlaybackUnavailable, match="not installed"):
        playback.build_playback_backend("paplay")

    monkeypatch.setattr("app.voice.playback.sys.platform", "linux")
    monkeypatch.setenv("VIBETALKER_PLAYBACK_BACKEND", "auto")
    monkeypatch.setattr("app.voice.playback.shutil.which", lambda name: None)
    with pytest.raises(playback.PlaybackUnavailable, match="No supported"):
        playback.build_playback_backend()

    monkeypatch.setattr("app.voice.playback.sys.platform", "darwin")
    with pytest.raises(playback.PlaybackUnavailable, match="afplay"):
        playback.build_playback_backend()


def test_build_playback_backend_selects_platform_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "app.voice.playback.shutil.which",
        lambda name: "/usr/bin/" + name if name in {"paplay", "afplay"} else None,
    )
    monkeypatch.setattr("app.voice.playback.sys.platform", "linux")
    monkeypatch.setenv("VIBETALKER_PLAYBACK_BACKEND", "auto")
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")
    backend = playback.build_playback_backend()
    assert backend.name == "paplay"
    assert backend.build_command(audio) == [
        "/usr/bin/paplay",
        str(audio),
    ]

    monkeypatch.setattr("app.voice.playback.sys.platform", "darwin")
    assert playback.build_playback_backend().name == "afplay"

    monkeypatch.setenv("VIBETALKER_PLAYBACK_BACKEND", "afplay")
    assert playback.build_playback_backend().name == "afplay"

    monkeypatch.setattr("app.voice.playback.shutil.which", lambda name: None)
    with pytest.raises(playback.PlaybackUnavailable, match="not installed"):
        playback.build_playback_backend("afplay")


def test_winsound_backend_rejects_non_windows(monkeypatch):
    monkeypatch.setattr("app.voice.playback.sys.platform", "linux")
    backend = playback.WinsoundBackend()
    assert backend.available() is False
    with pytest.raises(playback.PlaybackUnavailable, match="only available on Windows"):
        backend.play(Path("missing.wav"))


class FakePopen:
    def __init__(self, command, **kwargs):
        self.command = command
        self.kwargs = kwargs
        self.returncode = None
        self.poll_values = [None]
        self.terminated = False
        self.killed = False

    def poll(self):
        if self.poll_values:
            value = self.poll_values.pop(0)
            if value is not None:
                self.returncode = value
            return value
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def test_subprocess_playback_uses_no_shell_and_handles_success_timeout_cancel(
    monkeypatch, tmp_path
):
    audio = tmp_path / "a.wav"
    write_wav(audio)
    monkeypatch.setattr(
        "app.voice.playback.shutil.which",
        lambda name: f"/usr/bin/{name}",
    )
    created = []

    class SuccessPopen(FakePopen):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            self.poll_values = [None, 0]
            created.append(self)

    monkeypatch.setattr(
        "app.voice.playback.subprocess.Popen", SuccessPopen
    )
    backend = playback.SubprocessPlaybackBackend(
        "paplay", "paplay", lambda path: [path]
    )
    token = CancellationToken()
    assert backend.play(audio, token=token, max_seconds=1) is True
    assert created[0].command == ["/usr/bin/paplay", str(audio)]
    assert created[0].kwargs["shell"] is False
    assert created[0].kwargs["stdin"] is __import__("subprocess").DEVNULL

    class SlowPopen(FakePopen):
        def __init__(self, command, **kwargs):
            super().__init__(command, **kwargs)
            self.poll_values = [None] * 100
            created.append(self)

    monkeypatch.setattr("app.voice.playback.subprocess.Popen", SlowPopen)
    monkeypatch.setattr("app.voice.playback.time.sleep", lambda seconds: None)
    times = iter([0.0, 100.0])
    monkeypatch.setattr(
        "app.voice.playback.time.monotonic", lambda: next(times, 100.0)
    )
    assert backend.play(audio, max_seconds=1) is False
    assert created[-1].terminated is True

    cancel = CancellationToken()
    cancel.cancel()
    assert backend.play(audio, token=cancel, max_seconds=1) is False


def test_play_audio_file_delegates_to_backend(monkeypatch, tmp_path):
    calls = {}

    class FakeBackend:
        def play(self, path, **kwargs):
            calls["path"] = path
            calls.update(kwargs)
            return True

    monkeypatch.setattr(
        "app.voice.playback.build_playback_backend",
        lambda name: FakeBackend(),
    )
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")
    token = CancellationToken()
    assert playback.play_audio_file(
        audio, token=token, backend_name="paplay", max_seconds=12
    ) is True
    assert calls == {
        "path": audio,
        "token": token,
        "max_seconds": 12,
    }
