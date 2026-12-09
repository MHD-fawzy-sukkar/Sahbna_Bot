"""Application use cases orchestrating domain ports with zero framework coupling."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.modules.youtube.domain.entities import (
    JAMENDO_TRACK_ID_PATTERN, AudioAsset, RemoteAudio, YouTubeTrack, is_valid_track_id,
)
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
    """Search an audio source for matching tracks."""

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
        remote_audio: Callable[[str], RemoteAudio | None] | None = None,
        jamendo_provider: AudioProviderPort | None = None,
    ) -> None:
        self._provider = provider
        self._cache = cache
        self._timeout_seconds = timeout_seconds
        self._remote_audio = remote_audio
        self._jamendo = jamendo_provider

    def get_remote_audio(self, track_id: str) -> RemoteAudio | None:
        return self._remote_audio(track_id) if self._remote_audio else None

    async def get_cached_file_id(self, video_id: str) -> str | None:
        if JAMENDO_TRACK_ID_PATTERN.fullmatch(video_id):
            return None
        return await self._cache.get(video_id)

    async def remember_file_id(self, video_id: str, file_id: str, title: str) -> None:
        # Jamendo artists can withdraw download permission between requests.
        if not JAMENDO_TRACK_ID_PATTERN.fullmatch(video_id):
            await self._cache.set(video_id, file_id, title)

    async def invalidate_cache(self, video_id: str, rejected_file_id: str) -> None:
        await self._cache.invalidate(video_id, rejected_file_id)

    async def download_fresh(self, video_id: str) -> AudioAsset:
        if not is_valid_track_id(video_id):
            raise VideoUnavailableError("Invalid audio track ID.")
        return await asyncio.wait_for(
            self._provider_for(video_id).download_audio(video_id),
            timeout=self._timeout_seconds,
        )

    def cleanup_asset(self, video_id: str, temp_dir: Path | None) -> None:
        self._provider_for(video_id).cleanup(temp_dir)

    def _provider_for(self, video_id: str) -> AudioProviderPort:
        if self._jamendo is not None and JAMENDO_TRACK_ID_PATTERN.fullmatch(video_id):
            return self._jamendo
        return self._provider
