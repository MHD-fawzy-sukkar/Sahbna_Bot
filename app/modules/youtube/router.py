"""Composition root for the YouTube Audio vertical slice.

Wires infrastructure adapters -> application use cases -> presentation handlers
and exposes `router` for automatic discovery by `app.core.loader`.
"""

from __future__ import annotations

import os
from pathlib import Path

from aiogram import Router

from app.modules.youtube.application.use_cases import (
    FetchAudioUseCase,
    SearchTracksUseCase,
)
from app.modules.youtube.infrastructure.cache import InMemoryFileIdCache
from app.modules.youtube.infrastructure.archive_provider import ArchiveAudioProvider
from app.modules.youtube.infrastructure.cookies import CookieResolver
from app.modules.youtube.infrastructure.ffmpeg import FfmpegAudioConverter
from app.modules.youtube.infrastructure.jamendo_provider import JamendoAudioProvider
from app.modules.youtube.infrastructure.postgres_cache import PostgresFileIdCache
from app.modules.youtube.infrastructure.ytdlp_provider import YtDlpAudioProvider
from app.modules.youtube.presentation.handlers import YouTubeHandlers


def create_youtube_router() -> Router:
    """Construct and wire an isolated YouTube module Router."""
    youtube = YtDlpAudioProvider(cookie_resolver=CookieResolver(), converter=FfmpegAudioConverter())
    jamendo = JamendoAudioProvider()
    archive = ArchiveAudioProvider(youtube)
    cache_path = os.getenv("YT_FILE_ID_CACHE_PATH")
    local_cache = InMemoryFileIdCache(max_entries=500, path=Path(cache_path) if cache_path else None)
    cache = PostgresFileIdCache(local_cache)

    fetch_use_case = FetchAudioUseCase(
        provider=archive, cache=cache, remote_audio=archive.get_remote_audio, jamendo_provider=jamendo,
    )

    slice_router = Router(name="youtube")
    slice_router.startup.register(jamendo.start)
    slice_router.startup.register(cache.start)
    slice_router.shutdown.register(cache.close)
    YouTubeHandlers(
        search_use_case=SearchTracksUseCase(provider=youtube),
        fetch_use_case=fetch_use_case,
        archive_search_use_case=SearchTracksUseCase(provider=archive),
        jamendo_search_use_case=SearchTracksUseCase(provider=jamendo),
    ).register(slice_router)
    return slice_router


router = create_youtube_router()
