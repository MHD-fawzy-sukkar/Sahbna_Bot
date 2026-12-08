"""Pure domain entities and value helpers for YouTube audio tracks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")
ARCHIVE_TRACK_ID_PATTERN = re.compile(r"^ar_[a-f0-9]{16}$")
JAMENDO_TRACK_ID_PATTERN = re.compile(r"^jm_[0-9]{1,12}$")
MAX_TELEGRAM_AUDIO_BYTES = 49_000_000  # Safe margin under Telegram Bot API's 50 MB limit


@dataclass(frozen=True, slots=True)
class YouTubeTrack:
    """Lightweight metadata representing a single YouTube search match."""

    video_id: str
    title: str
    duration_seconds: int | None
    uploader: str | None = None
    source: str = "youtube"
    source_url: str | None = None
    can_download: bool = True

    @property
    def url(self) -> str:
        return self.source_url or f"https://www.youtube.com/watch?v={self.video_id}"


@dataclass(frozen=True, slots=True)
class DownloadMetrics:
    """Structured phase timings and stream details for observability."""

    probe_ms: int
    download_ms: int
    format_id: str
    extension: str
    protocol: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class AudioAsset:
    """Downloaded temporary audio file ready for Telegram delivery."""

    file_path: Path
    temp_dir: Path
    title: str
    performer: str
    duration_seconds: int | None
    metrics: DownloadMetrics | None = None
    caption: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteAudio:
    """Public MP3 that Telegram can retrieve directly."""

    url: str
    title: str
    performer: str
    duration_seconds: int | None
    caption: str


def is_valid_video_id(video_id: str) -> bool:
    """Return True if `video_id` matches YouTube's standard 11-character ID format."""
    return bool(VIDEO_ID_PATTERN.fullmatch(video_id))


def is_valid_track_id(track_id: str) -> bool:
    return bool(
        VIDEO_ID_PATTERN.fullmatch(track_id)
        or ARCHIVE_TRACK_ID_PATTERN.fullmatch(track_id)
        or JAMENDO_TRACK_ID_PATTERN.fullmatch(track_id)
    )


def format_duration(seconds: int | float | None) -> str:
    """Format duration seconds as `M:SS` or `H:MM:SS` (`--:--` when unknown)."""
    if seconds is None:
        return "--:--"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3_600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def truncate_title(title: str, max_length: int = 42) -> str:
    """Truncate a track title cleanly to fit mobile Telegram inline buttons."""
    cleaned = " ".join(title.split())
    if len(cleaned) <= max_length:
        return cleaned
    return f"{cleaned[: max_length - 1].rstrip()}…"
