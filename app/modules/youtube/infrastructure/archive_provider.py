"""Use the bundled Arabic music indexes before falling back to YouTube."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import aiohttp

from app.modules.youtube.domain.entities import MAX_TELEGRAM_AUDIO_BYTES, AudioAsset, RemoteAudio, YouTubeTrack
from app.modules.youtube.domain.errors import DownloadFailedError, FileTooLargeError, VideoUnavailableError
from app.modules.youtube.domain.ports import AudioProviderPort

logger = logging.getLogger(__name__)
_INDEX_PATH = Path(__file__).with_name("compmusic-index.json")
_CLASSICS_PATH = Path(__file__).with_name("arabic-classics-index.json")
_SOURCE = "https://zenodo.org/records/1291776"
_ARABIC_VARIANTS = str.maketrans("أإآٱىة", "اااايه")
_ARCHIVE_ORIGIN = "https://archive.org"
_TELEGRAM_URL_AUDIO_LIMIT = 20_000_000


def _words(text: str) -> list[str]:
    plain = "".join(
        char for char in unicodedata.normalize("NFKC", text.casefold())
        if not unicodedata.combining(char) and char != "ـ"
    )
    return re.findall(r"[^\W_]+", plain.translate(_ARABIC_VARIANTS))


@dataclass(frozen=True, slots=True)
class ArchiveRecording:
    identifier: str
    filename: str
    title: str
    artist: str
    duration: int | None
    size: int
    tags: tuple[str, ...]
    source_label: str
    priority: int

    @property
    def track_id(self) -> str:
        identity = self.identifier if self.source_label == "CompMusic" else f"{self.identifier}/{self.filename}"
        return "ar_" + hashlib.sha256(identity.encode()).hexdigest()[:16]

    @property
    def item_url(self) -> str:
        return f"{_ARCHIVE_ORIGIN}/details/{quote(self.identifier, safe='')}"

    @property
    def audio_url(self) -> str:
        return (
            f"{_ARCHIVE_ORIGIN}/download/{quote(self.identifier, safe='')}/"
            f"{quote(self.filename, safe='')}"
        )

    @property
    def caption(self) -> str:
        if self.source_label != "CompMusic":
            return f"{self.title}\n{self.artist}\n{self.source_label}\n{self.item_url}"
        return (
            f"{self.title}\n{self.artist}\n"
            "CompMusic — Chaachoo, Sordo, Pretto, Caro Repetto, Bozkurt & Serra · CC BY-NC 4.0\n"
            f"{_SOURCE}"
        )


class ArchiveFirstAudioProvider:
    """Search the local indexes and fetch their MP3s on demand."""

    def __init__(self, youtube: AudioProviderPort, index_path: Path = _INDEX_PATH) -> None:
        self._youtube = youtube
        self._records: dict[str, ArchiveRecording] = {}
        self._index: list[tuple[ArchiveRecording, tuple[str, ...], frozenset[str]]] = []
        rows = json.loads(index_path.read_text(encoding="utf-8"))
        if index_path == _INDEX_PATH:
            rows.extend(json.loads(_CLASSICS_PATH.read_text(encoding="utf-8")))
        for row in rows:
            track = ArchiveRecording(
                row["identifier"], row["filename"], row["title"], row["artist"],
                row["duration"], row["bytes"], tuple(row["tags"]),
                row.get("source_label", "CompMusic"), row.get("priority", 0),
            )
            self._records[track.track_id] = track
            title = tuple(_words(track.title))
            aliases = tuple(row.get("aliases", []))
            searchable = frozenset(_words(" ".join((track.title, track.artist, *track.tags, *aliases))))
            self._index.append((track, title, searchable))

    async def search(self, query: str, limit: int = 3) -> list[YouTubeTrack]:
        # Users can explicitly choose YouTube even when the archive has a match.
        if query.startswith("يوتيوب "):
            return await self._youtube.search(query.removeprefix("يوتيوب ").strip(), limit)

        query_words = _words(query)
        if not query_words:
            return await self._youtube.search(query, limit)

        wanted = set(query_words)
        matches = [
            (len(wanted.intersection(title)), recording)
            for recording, title, searchable in self._index
            if wanted.issubset(searchable)
        ]
        if not matches:
            return await self._youtube.search(query, limit)
        matches.sort(key=lambda hit: (-hit[0], -hit[1].priority, hit[1].size))
        return [
            YouTubeTrack(
                recording.track_id, recording.title, recording.duration, recording.artist,
                source="archive",
                source_url=recording.item_url,
            )
            for _, recording in matches[:limit]
        ]

    def get_remote_audio(self, track_id: str) -> RemoteAudio | None:
        recording = self._records.get(track_id)
        if recording is None or recording.size >= _TELEGRAM_URL_AUDIO_LIMIT:
            return None
        return RemoteAudio(recording.audio_url, recording.title, recording.artist, recording.duration, recording.caption)

    async def download_audio(self, video_id: str) -> AudioAsset:
        if not video_id.startswith("ar_"):
            return await self._youtube.download_audio(video_id)
        recording = self._records.get(video_id)
        if recording is None:
            raise VideoUnavailableError("Archive recording is no longer indexed.")
        if recording.size > MAX_TELEGRAM_AUDIO_BYTES:
            raise FileTooLargeError("Archive MP3 is too large for Telegram.")

        directory = Path(tempfile.mkdtemp(prefix="sahbna_archive_"))
        audio_path = directory / "audio.mp3"
        try:
            await self._download_mp3(recording.audio_url, audio_path, recording.size)
        except BaseException:
            self.cleanup(directory)
            raise

        logger.info("Archive audio downloaded", extra={"track_id": video_id, "bytes": recording.size})
        return AudioAsset(
            audio_path, directory, recording.title, recording.artist, recording.duration,
            caption=recording.caption,
        )

    @staticmethod
    async def _download_mp3(url: str, path: Path, expected_bytes: int) -> None:
        timeout = aiohttp.ClientTimeout(total=35, sock_connect=5, sock_read=10)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                # The archive delegates file delivery to its storage hosts.
                for _ in range(5):
                    async with session.get(url, allow_redirects=False) as response:
                        if response.status in {301, 302, 303, 307, 308}:
                            target = response.headers.get("Location", "")
                            destination = urlsplit(target)
                            hostname = destination.hostname or ""
                            if destination.scheme != "https" or not (
                                hostname == "archive.org" or hostname.endswith(".archive.org")
                            ) or destination.netloc != hostname:
                                raise DownloadFailedError("Archive download used an unexpected host.")
                            url = target
                            continue
                        response.raise_for_status()
                        if response.content_type not in {"audio/mpeg", "application/octet-stream"}:
                            raise DownloadFailedError("The archive did not return MP3 audio.")
                        size = 0
                        with path.open("wb") as file:
                            async for chunk in response.content.iter_chunked(128 * 1024):
                                size += len(chunk)
                                if size > MAX_TELEGRAM_AUDIO_BYTES:
                                    raise FileTooLargeError("Archive MP3 is too large for Telegram.")
                                if size > expected_bytes:
                                    raise DownloadFailedError("Archive MP3 size changed.")
                                file.write(chunk)
                        if size != expected_bytes:
                            raise DownloadFailedError("Archive MP3 download was incomplete.")
                        return
        except (aiohttp.ClientError, OSError) as exc:
            raise DownloadFailedError("Could not retrieve the archive MP3.") from exc
        raise DownloadFailedError("Archive MP3 exceeded the redirect limit.")

    def cleanup(self, temp_dir: Path | None) -> None:
        self._youtube.cleanup(temp_dir)
