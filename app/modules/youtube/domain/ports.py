"""Domain ports (interfaces) decoupling application use cases from external infrastructure."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from app.modules.youtube.domain.entities import AudioAsset, YouTubeTrack


class AudioProviderPort(Protocol):
    """Contract for searching and downloading audio tracks from YouTube."""

    async def search(self, query: str, limit: int = 3) -> list[YouTubeTrack]:
        """Search for tracks matching `query` and return up to `limit` results."""

    async def download_audio(self, video_id: str) -> AudioAsset:
        """Download an audio track into a temporary directory."""

    def cleanup(self, temp_dir: Path | None) -> None:
        """Delete the temporary directory created for an audio asset."""


class FileIdCachePort(Protocol):
    """Contract for caching Telegram file_ids keyed by YouTube video_id."""

    async def get(self, video_id: str) -> str | None:
        """Return a cached Telegram file_id if present."""

    async def set(self, video_id: str, file_id: str, title: str) -> None:
        """Store a Telegram file_id for instant future reuse."""

    async def invalidate(self, video_id: str, rejected_file_id: str) -> None:
        """Remove a stale or rejected file_id from the cache."""
