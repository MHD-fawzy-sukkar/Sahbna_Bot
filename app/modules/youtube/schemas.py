"""Domain schemas, formatting helpers, and exceptions for the YouTube Audio module."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
MAX_TELEGRAM_AUDIO_BYTES = 49 * 1024 * 1024  # Safe margin under Telegram Bot API's 50 MB upload cap


class YouTubeError(Exception):
    """Base domain error for YouTube audio operations."""


class FileTooLargeError(YouTubeError):
    """Raised when even the smallest available audio stream exceeds Telegram's 50 MB limit."""


class VideoUnavailableError(YouTubeError):
    """Raised when a video is live, private, unavailable, or invalid."""


class BotBlockedError(YouTubeError):
    """Raised when YouTube blocks the cloud server IP and requires cookies."""


class DownloadFailedError(YouTubeError):
    """Raised when yt-dlp / ffmpeg fails to download or convert the audio."""


@dataclass(frozen=True, slots=True)
class YouTubeTrack:
    """Lightweight metadata for a YouTube search result."""

    video_id: str
    title: str
    duration_seconds: int | None
    uploader: str | None = None

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"


@dataclass(frozen=True, slots=True)
class DownloadedAudio:
    """Represents a temporary extracted MP3 file ready to send to Telegram."""

    file_path: Path
    temp_dir: Path
    title: str
    performer: str
    duration_seconds: int | None


def is_valid_video_id(video_id: str) -> bool:
    """Return True if `video_id` matches YouTube's 11-character ID format."""
    return bool(VIDEO_ID_PATTERN.fullmatch(video_id))


def format_duration(seconds: int | float | None) -> str:
    """Format duration seconds as `M:SS` or `H:MM:SS` (or `--:--` if unknown)."""
    if seconds is None:
        return "--:--"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3_600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def truncate_title(title: str, max_length: int = 42) -> str:
    """Truncate a track title cleanly for Telegram inline keyboard buttons."""
    cleaned = " ".join(title.split())
    if len(cleaned) <= max_length:
        return cleaned
    return f"{cleaned[: max_length - 1].rstrip()}…"
