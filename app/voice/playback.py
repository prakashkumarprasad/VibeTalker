"""Cross-platform local audio playback backends.

Playback is optional and never blocks application startup. Backends run with
explicit argument lists (no shell) and support cooperative cancellation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

from ..cancellation import CancellationToken


class PlaybackUnavailable(RuntimeError):
    """Raised when no usable audio playback backend is available."""


class PlaybackBackend:
    name = "base"

    def available(self) -> bool:
        return False

    def play(
        self,
        path: Path,
        *,
        token: CancellationToken | None = None,
        max_seconds: int = 30,
    ) -> bool:  # pragma: no cover - interface
        raise NotImplementedError


def _wav_duration_seconds(path: Path, fallback: int) -> float:
    try:
        with wave.open(str(path), "rb") as wav_file:
            rate = wav_file.getframerate()
            if rate <= 0:
                return float(fallback)
            duration = wav_file.getnframes() / float(rate)
            return max(0.1, min(duration, float(fallback)))
    except Exception:
        return float(fallback)


class WinsoundBackend(PlaybackBackend):
    name = "winsound"

    def available(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import winsound  # noqa: F401
        except Exception:
            return False
        return True

    def play(
        self,
        path: Path,
        *,
        token: CancellationToken | None = None,
        max_seconds: int = 30,
    ) -> bool:
        if not self.available():
            raise PlaybackUnavailable(
                "winsound playback is only available on Windows."
            )
        import winsound

        duration = _wav_duration_seconds(path, max_seconds)
        deadline = time.monotonic() + duration + 1.0
        try:
            winsound.PlaySound(
                str(path),
                winsound.SND_FILENAME | winsound.SND_ASYNC,
            )
            while time.monotonic() < deadline:
                if token is not None and token.is_cancelled():
                    return False
                if not _winsound_busy():
                    break
                time.sleep(0.05)
            return not (token is not None and token.is_cancelled())
        except RuntimeError as exc:
            raise PlaybackUnavailable(
                f"Windows audio playback failed: {exc}"
            ) from exc
        finally:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass


def _winsound_busy() -> bool:
    # winsound has no completion query; approximate immediate completion by
    # returning False only after the caller's deadline loop, so report busy.
    return True


class SubprocessPlaybackBackend(PlaybackBackend):
    """Play audio with a platform command such as afplay, paplay, or aplay."""

    def __init__(self, name: str, executable: str, args_builder) -> None:
        self.name = name
        self.executable = executable
        self._args_builder = args_builder

    def available(self) -> bool:
        return bool(shutil.which(self.executable))

    def build_command(self, path: Path) -> list[str]:
        executable = shutil.which(self.executable)
        if not executable:
            raise PlaybackUnavailable(
                f"Playback command '{self.executable}' was not found on PATH."
            )
        return [executable, *self._args_builder(str(path))]

    def play(
        self,
        path: Path,
        *,
        token: CancellationToken | None = None,
        max_seconds: int = 30,
    ) -> bool:
        command = self.build_command(path)
        if token is not None and token.is_cancelled():
            return False

        creationflags = 0
        start_new_session = False
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            start_new_session = True

        try:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                start_new_session=start_new_session,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise PlaybackUnavailable(
                f"Could not start {self.name} playback: {exc}"
            ) from exc

        deadline = time.monotonic() + max_seconds + 5
        try:
            while proc.poll() is None:
                if token is not None and token.is_cancelled():
                    return False
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.05)
            return proc.returncode == 0
        finally:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=1.5)
                    except Exception:
                        pass


_LINUX_CANDIDATES = (
    ("paplay", "paplay", lambda path: [path]),
    ("aplay", "aplay", lambda path: ["-q", path]),
    (
        "ffplay",
        "ffplay",
        lambda path: [
            "-nodisp",
            "-autoexit",
            "-loglevel",
            "quiet",
            path,
        ],
    ),
    ("mpv", "mpv", lambda path: ["--no-video", "--really-quiet", path]),
)


def build_playback_backend(name: str | None = None) -> PlaybackBackend:
    """Select a playback backend from configuration or platform defaults."""

    selected = (
        name
        or os.getenv("VIBETALKER_PLAYBACK_BACKEND", "auto")
    ).strip().lower() or "auto"

    winsound_backend = WinsoundBackend()

    if selected == "winsound":
        if not winsound_backend.available():
            raise PlaybackUnavailable(
                "Playback backend 'winsound' requires Windows and the "
                "winsound module."
            )
        return winsound_backend

    explicit: dict[str, SubprocessPlaybackBackend] = {
        "afplay": SubprocessPlaybackBackend(
            "afplay", "afplay", lambda path: [path]
        ),
    }
    for backend_name, executable, builder in _LINUX_CANDIDATES:
        explicit[backend_name] = SubprocessPlaybackBackend(
            backend_name, executable, builder
        )

    if selected != "auto":
        backend = explicit.get(selected)
        if backend is None:
            raise PlaybackUnavailable(
                f"Unknown playback backend '{selected}'. Use auto, winsound, "
                "afplay, paplay, aplay, ffplay, or mpv."
            )
        if not backend.available():
            raise PlaybackUnavailable(
                f"Playback backend '{selected}' is not installed on PATH."
            )
        return backend

    if sys.platform == "win32":
        if winsound_backend.available():
            return winsound_backend
        raise PlaybackUnavailable(
            "No Windows audio playback backend is available (winsound missing)."
        )

    if sys.platform == "darwin":
        afplay = explicit["afplay"]
        if afplay.available():
            return afplay
        raise PlaybackUnavailable(
            "macOS playback requires 'afplay', which was not found on PATH."
        )

    for backend_name, _, _ in _LINUX_CANDIDATES:
        backend = explicit[backend_name]
        if backend.available():
            return backend

    raise PlaybackUnavailable(
        "No supported audio playback backend was found. Install paplay "
        "(PulseAudio), aplay (ALSA), ffplay (FFmpeg), or mpv, or set "
        "VIBETALKER_PLAYBACK_BACKEND."
    )


def play_audio_file(
    path: Path,
    *,
    token: CancellationToken | None = None,
    backend_name: str | None = None,
    max_seconds: int = 30,
) -> bool:
    """Play a WAV file with the configured backend."""

    backend = build_playback_backend(backend_name)
    return backend.play(path, token=token, max_seconds=max_seconds)
