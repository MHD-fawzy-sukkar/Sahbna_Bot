"""Domain layer for the YouTube Audio vertical slice (pure Python, zero framework dependencies)."""

from app.modules.youtube.domain.entities import (
    MAX_TELEGRAM_AUDIO_BYTES,
    AudioAsset,
    DownloadMetrics,
    YouTubeTrack,
    format_duration,
    is_valid_video_id,
    truncate_title,
)
from app.modules.youtube.domain.errors import (
    BotBlockedError,
    DownloadFailedError,
    FileTooLargeError,
    VideoUnavailableError,
    YouTubeError,
)
from app.modules.youtube.domain.ports import AudioProviderPort, FileIdCachePort

__all__ = [
    "AudioAsset",
    "AudioProviderPort",
    "BotBlockedError",
    "DownloadFailedError",
    "DownloadMetrics",
    "FileIdCachePort",
    "FileTooLargeError",
    "MAX_TELEGRAM_AUDIO_BYTES",
    "VideoUnavailableError",
    "YouTubeError",
    "YouTubeTrack",
    "format_duration",
    "is_valid_video_id",
    "truncate_title",
]
