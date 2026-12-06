"""Application use cases orchestrating domain ports with zero framework coupling."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from app.modules.youtube.domain.entities import AudioAsset, YouTubeTrack, is_valid_video_id
from app.modules.youtube.domain.errors import VideoUnavailableError
from app.modules.youtube.domain.ports import AudioProviderPort, FileIdCachePort

_DEFAULT_DOWNLOAD_TIMEOUT_SECONDS = 150


@dataclass(frozen=True, slots=True)
class FetchAudioResult:
    """Result returned by FetchAudioUseCase: either a cached Telegram file_id or a fresh asset."""

    cached_file_id: str | None = None
    asset: AudioAsset | None = None

    @property
    def is_cache_hit(self) -> bool:
        return self.cached_file_id is not None


class SearchTracksUseCase:
    """Search YouTube for matching audio tracks."""

    def __init__(self, provider: AudioProviderPort) -> None:
        self._provider = provider

    async def execute(self, query: str, limit: int = 3) -> list[YouTubeTrack]:
        cleaned = query.strip()
        if not cleaned:
            return []
        return await self._provider.search(cleaned, limit=limit)


class FetchAudioUseCase:
    """Retrieve audio either from the instant Telegram file_id cache or via the audio provider."""

    def __init__(
        self,
        provider: AudioProviderPort,
        cache: FileIdCachePort,
        timeout_seconds: int = _DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    ) -> None:
        self._provider = provider
        self._cache = cache
        self._timeout_seconds = timeout_seconds

    def get_cached_file_id(self, video_id: str) -> str | None:
        return self._cache.get(video_id)

    def remember_file_id(self, video_id: str, file_id: str) -> None:
        self._cache.set(video_id, file_id)

    def invalidate_cache(self, video_id: str) -> None:
        self._cache.invalidate(video_id)

    async def download_fresh(self, video_id: str) -> AudioAsset:
        if not is_valid_video_id(video_id):
            raise VideoUnavailableError("Invalid YouTube video ID.")
        return await asyncio.wait_for(
            self._provider.download_audio(video_id),
            timeout=self._timeout_seconds,
        )

    def cleanup_asset(self, temp_dir: Path | None) -> None:
        self._provider.cleanup(temp_dir)
