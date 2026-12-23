"""Optional cross-platform voice input/output helpers."""

from .playback import (
    PlaybackBackend,
    PlaybackUnavailable,
    WinsoundBackend,
    SubprocessPlaybackBackend,
    build_playback_backend,
    play_audio_file,
)

__all__ = [
    "PlaybackBackend",
    "PlaybackUnavailable",
    "WinsoundBackend",
    "SubprocessPlaybackBackend",
    "build_playback_backend",
    "play_audio_file",
]
