"""Search and retrieve artist-enabled MP3 downloads through Jamendo's API."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp

from app.core.config import Settings
from app.modules.youtube.domain.entities import (
    JAMENDO_TRACK_ID_PATTERN,
    MAX_TELEGRAM_AUDIO_BYTES,
    AudioAsset,
    YouTubeTrack,
)
from app.modules.youtube.domain.errors import DownloadFailedError, FileTooLargeError, VideoUnavailableError
from app.modules.youtube.infrastructure.archive_provider import _words

_TRACKS_URL = "https://api.jamendo.com/v3.0/tracks/"
_DOWNLOAD_HOSTS = {"mp3d.jamendo.com", "storage.jamendo.com"}
_REDIRECTS = {301, 302, 303, 307, 308}
_INSTRUMENT_SEARCH_ALIASES = {"عود": "Oud"}
_LICENSE_URL = re.compile(
    r"https?://creativecommons\.org/(?:licenses/(?:by|by-sa|by-nd|by-nc|by-nc-sa|by-nc-nd)|"
    r"publicdomain/zero)/[0-9.]+(?:/[a-z-]+)?/?"
)


def _download_url(url: str) -> bool:
    try:
        target = urlsplit(url)
    except ValueError:
        return False
    host = target.hostname or ""
    return target.scheme == "https" and target.netloc == host and (
        host in _DOWNLOAD_HOSTS or host.endswith(".storage.jamendo.com")
    )


class JamendoAudioProvider:
    def __init__(self, client_id: str | None = None) -> None:
        self._client_id = client_id

    async def start(self, settings: Settings | None = None) -> None:
        if settings and settings.jamendo_client_id:
            self._client_id = settings.jamendo_client_id.get_secret_value().strip()

    async def _tracks(self, **params: str) -> list[dict]:
        if not self._client_id:
            raise DownloadFailedError("Jamendo client ID is not configured.")
        try:
            timeout = aiohttp.ClientTimeout(total=5, sock_connect=3)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    _TRACKS_URL,
                    params={"client_id": self._client_id, "format": "json", "audiodlformat": "mp31", **params},
                    allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        raise DownloadFailedError("Jamendo metadata is unavailable.")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(16384):
                        body.extend(chunk)
                        if len(body) > 512_000:
                            raise DownloadFailedError("Jamendo metadata exceeded its size limit.")
                    result = json.loads(body)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            raise DownloadFailedError("Jamendo metadata is unavailable.") from exc
        if not isinstance(result, dict) or not isinstance(result.get("headers"), dict):
            raise DownloadFailedError("Jamendo returned invalid metadata.")
        if result["headers"].get("status") != "success" or not isinstance(result.get("results"), list):
            raise DownloadFailedError("Jamendo declined the metadata request.")
        return [row for row in result["results"] if isinstance(row, dict)]

    @staticmethod
    def _track(row: dict) -> YouTubeTrack | None:
        track_id = f"jm_{row.get('id', '')}"
        title = row.get("name")
        artist = row.get("artist_name")
        duration = row.get("duration")
        url = row.get("audiodownload")
        license_url = row.get("license_ccurl")
        if (
            not JAMENDO_TRACK_ID_PATTERN.fullmatch(track_id)
            or row.get("audiodownload_allowed") is not True
            or not isinstance(url, str) or not _download_url(url)
            or not isinstance(license_url, str)
            or not _LICENSE_URL.fullmatch(license_url)
            or not isinstance(title, str) or not title.strip()
            or not isinstance(artist, str) or not artist.strip()
        ):
            return None
        return YouTubeTrack(
            track_id, title.strip()[:160], duration if type(duration) is int and duration > 0 else None,
            artist.strip()[:100], source="jamendo", source_url=f"https://www.jamendo.com/track/{track_id[3:]}",
        )

    async def search(self, query: str, limit: int = 3) -> list[YouTubeTrack]:
        words = _words(query)
        if len(query) > 160 or limit < 1 or not words:
            return []

        alias = _INSTRUMENT_SEARCH_ALIASES.get(" ".join(words))
        fallback = ("search", alias) if alias else ("namesearch", query)
        for field, term in (("search", query), fallback):
            wanted = set(_words(term))
            rows = await self._tracks(**{field: term}, type="single albumtrack", limit="35")
            matches = {}
            for row in rows:
                track = self._track(row)
                if track and wanted.issubset(_words(f"{track.title} {track.uploader}")):
                    matches.setdefault(track.video_id, track)
            if matches:
                return list(matches.values())[:limit]
        return []

    async def download_audio(self, track_id: str) -> AudioAsset:
        if not JAMENDO_TRACK_ID_PATTERN.fullmatch(track_id):
            raise VideoUnavailableError("Invalid Jamendo track ID.")
        rows = await self._tracks(id=track_id[3:], type="single albumtrack", limit="1")
        track = self._track(rows[0]) if rows else None
        if not track or track.video_id != track_id:
            raise VideoUnavailableError("Jamendo no longer permits this download.")

        directory = Path(tempfile.mkdtemp(prefix="sahbna_jamendo_"))
        path = directory / "audio.mp3"
        try:
            await self._save_mp3(rows[0]["audiodownload"], path)
        except BaseException:
            self.cleanup(directory)
            raise
        license_url = rows[0]["license_ccurl"].replace("http://", "https://", 1)
        caption = f"{track.title} — {track.uploader}\nJamendo · {track.url}\n{license_url[:160]}"
        return AudioAsset(path, directory, track.title, track.uploader or "Jamendo", track.duration_seconds, caption=caption)

    @staticmethod
    async def _save_mp3(url: str, path: Path) -> None:
        try:
            timeout = aiohttp.ClientTimeout(total=25, sock_connect=4, sock_read=8)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                for _ in range(4):
                    if not _download_url(url):
                        raise DownloadFailedError("Jamendo sent an unexpected download host.")
                    async with session.get(url, allow_redirects=False) as response:
                        if response.status in _REDIRECTS:
                            url = urljoin(url, response.headers.get("Location", ""))
                            continue
                        if response.status != 200:
                            raise DownloadFailedError("Jamendo did not return an MP3.")
                        if (response.content_length or 0) > MAX_TELEGRAM_AUDIO_BYTES:
                            raise FileTooLargeError("Jamendo MP3 is too large for Telegram.")
                        # Jamendo's download server can label MP3 bytes as text/html.
                        header = await response.content.readexactly(10)
                        has_id3 = header.startswith(b"ID3") and header[3] in {2, 3, 4} and max(header[6:10]) < 128
                        has_mpeg_frame = header[0] == 255 and header[1] & 0xE0 == 0xE0 and header[1] & 0x06 == 0x02
                        if not (has_id3 or has_mpeg_frame):
                            raise DownloadFailedError("Jamendo did not return MP3 audio.")
                        size = len(header)
                        with path.open("wb") as output:
                            output.write(header)
                            async for chunk in response.content.iter_chunked(128 * 1024):
                                size += len(chunk)
                                if size > MAX_TELEGRAM_AUDIO_BYTES:
                                    raise FileTooLargeError("Jamendo MP3 is too large for Telegram.")
                                output.write(chunk)
                        if size and (response.content_length is None or size == response.content_length):
                            return
                        raise DownloadFailedError("Jamendo returned an incomplete MP3.")
        except (aiohttp.ClientError, asyncio.TimeoutError, asyncio.IncompleteReadError, OSError, ValueError) as exc:
            raise DownloadFailedError("Could not retrieve the Jamendo MP3.") from exc
        raise DownloadFailedError("Jamendo exceeded the redirect limit.")

    @staticmethod
    def cleanup(temp_dir: Path | None) -> None:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
