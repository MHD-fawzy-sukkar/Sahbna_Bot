"""Find recordings in Internet Archive and retrieve their MP3 files."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import tempfile
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from urllib.parse import quote, urlsplit

import aiohttp

from app.modules.youtube.domain.entities import MAX_TELEGRAM_AUDIO_BYTES, AudioAsset, RemoteAudio, YouTubeTrack
from app.modules.youtube.domain.errors import (
    ArchiveSearchError,
    DownloadFailedError,
    FileTooLargeError,
    VideoUnavailableError,
)
from app.modules.youtube.domain.ports import AudioProviderPort

logger = logging.getLogger(__name__)
_INDEX_PATH = Path(__file__).with_name("compmusic-index.json")
_CLASSICS_PATH = Path(__file__).with_name("arabic-classics-index.json")
_SOURCE = "https://zenodo.org/records/1291776"
_ARABIC_VARIANTS = str.maketrans("أإآٱىة", "اااايه")
_ARCHIVE_ORIGIN = "https://archive.org"
_TELEGRAM_URL_AUDIO_LIMIT = 20_000_000
_ARCHIVE_ITEM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
_MAX_SEARCH_ITEMS = 8
_MAX_ONLINE_RECORDINGS = 512
_CHAPTER_TITLE = re.compile(r"^(?:\d+\s*[-.:–]?\s*)?باب\s*[:：]")


def _words(text: str, *, normalize_arabic: bool = True) -> list[str]:
    plain = "".join(
        char for char in unicodedata.normalize("NFKC", text.casefold())
        if not unicodedata.combining(char) and char != "ـ"
    )
    return re.findall(r"[^\W_]+", plain.translate(_ARABIC_VARIANTS) if normalize_arabic else plain)


def _contains_phrase(text: str, phrase: str) -> bool:
    return f" {phrase} " in f" {' '.join(_words(text))} "


def _text(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return next((part.strip() for part in value if isinstance(part, str) and part.strip()), "")
    return ""


def _duration(value: object) -> int | None:
    try:
        seconds = float(str(value))
        return round(seconds) if 0 < seconds < 86400 else None
    except ValueError:
        return None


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


class ArchiveAudioProvider:
    """Search local and live Archive metadata and route other sources for delivery."""

    def __init__(self, alternate_provider: AudioProviderPort, index_path: Path = _INDEX_PATH) -> None:
        self._alternate_provider = alternate_provider
        self._records: dict[str, ArchiveRecording] = {}
        self._online_records: OrderedDict[str, ArchiveRecording] = OrderedDict()
        self._metadata_requests = asyncio.Semaphore(8)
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
        query_words = _words(query)
        if not query_words or limit < 1:
            return []

        wanted = set(query_words)
        matches = [
            (len(wanted.intersection(title)), recording)
            for recording, title, searchable in self._index
            if wanted.issubset(searchable) and recording.size <= MAX_TELEGRAM_AUDIO_BYTES
        ]
        matches.sort(key=lambda hit: (-hit[0], -hit[1].priority, hit[1].size))
        recordings = [recording for _, recording in matches[:limit]]
        if not recordings:
            recordings = await self._search_online(query, query_words, limit)

        return [
            YouTubeTrack(
                recording.track_id, recording.title, recording.duration, recording.artist,
                source="archive", source_url=recording.item_url,
            )
            for recording in recordings
        ]

    async def _search_online(self, query: str, query_words: list[str], limit: int) -> list[ArchiveRecording]:
        if len(query) > 160 or len(query_words) > 12:
            return []

        terms = []
        title_terms = []
        for word in dict.fromkeys(_words(query, normalize_arabic=False)):
            variants = {word, word.translate(_ARABIC_VARIANTS)}
            if word.startswith("ا"):
                variants.update(letter + word[1:] for letter in "أإآ")
            if word.endswith("ه"):
                variants.add(word[:-1] + "ة")
            if word.endswith("ي"):
                variants.add(word[:-1] + "ى")
            title_terms.append("(" + " OR ".join(f'title:"{variant}"' for variant in sorted(variants)) + ")")
            terms.append("(" + " OR ".join(
                f'{field}:"{variant}"{boost}'
                for variant in sorted(variants)
                for field, boost in (("title", "^4"), ("creator", "^3"), ("subject", "^2"), ("description", ""))
            ) + ")")
        timeout = aiohttp.ClientTimeout(total=4, sock_connect=2, sock_read=3)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            results = await asyncio.gather(
                self._search_items(session, title_terms, _MAX_SEARCH_ITEMS),
                self._search_items(session, terms, _MAX_SEARCH_ITEMS),
                return_exceptions=True,
            )
            if all(isinstance(result, Exception) for result in results):
                raise ArchiveSearchError("Internet Archive search is unavailable.") from results[0]
            successful_lists = [result for result in results if isinstance(result, list)]
            identifiers = list(dict.fromkeys(
                identifier for group in zip_longest(*successful_lists) for identifier in group if identifier
            ))[:_MAX_SEARCH_ITEMS]
            items = await asyncio.gather(
                *(self._read_item(session, identifier, query_words) for identifier in identifiers),
                return_exceptions=True,
            )

        candidates = [candidate for item in items if isinstance(item, list) for candidate in item]
        if items and all(isinstance(item, Exception) for item in items):
            raise ArchiveSearchError("Internet Archive item metadata is unavailable.")
        candidates.sort(key=lambda hit: (-hit[0], hit[1].size))
        recordings = [recording for _, recording in candidates[:limit]]
        for recording in recordings:
            self._online_records[recording.track_id] = recording
            self._online_records.move_to_end(recording.track_id)
        while len(self._online_records) > _MAX_ONLINE_RECORDINGS:
            self._online_records.popitem(last=False)
        return recordings

    @staticmethod
    async def _search_items(session: aiohttp.ClientSession, terms: list[str], rows: int) -> list[str]:
        params = {
            "q": "mediatype:audio AND " + " AND ".join(terms),
            "fl[]": "identifier",
            "rows": rows,
            "output": "json",
        }
        async with session.get(
            f"{_ARCHIVE_ORIGIN}/advancedsearch.php", params=params, allow_redirects=False
        ) as response:
            response.raise_for_status()
            documents = (await response.json())["response"]["docs"]
        return [
            identifier for document in documents[:rows]
            if _ARCHIVE_ITEM_ID.fullmatch(identifier := _text(document.get("identifier")))
        ]

    async def _read_item(
        self, session: aiohttp.ClientSession, identifier: str, query_words: list[str]
    ) -> list[tuple[int, ArchiveRecording]]:
        async with self._metadata_requests:
            async with session.get(f"{_ARCHIVE_ORIGIN}/metadata/{identifier}", allow_redirects=False) as response:
                response.raise_for_status()
                item = await response.json()

        metadata = item.get("metadata", {})
        if item.get("is_dark") or str(metadata.get("access-restricted-item")).lower() == "true":
            return []
        item_title = _text(metadata.get("title"))
        item_artist = _text(metadata.get("creator"))
        files = []
        for file in item.get("files", []):
            name = _text(file.get("name"))
            if ("/" in name or "\\" in name or not name.lower().endswith(".mp3")
                    or str(file.get("private")).lower() == "true"):
                continue
            try:
                size = int(file.get("size", 0))
            except (TypeError, ValueError):
                continue
            if 0 < size <= MAX_TELEGRAM_AUDIO_BYTES:
                files.append((file, name, size))

        # An original MP3 and its bitrate variants are one recording.
        originals = {name for file, name, _ in files if not file.get("original")}
        files = [(file, name, size) for file, name, size in files if file.get("original") not in originals]
        track_count = len({
            file.get("original") or file.get("name") for file in item.get("files", [])
            if _text(file.get("name")).lower().endswith(".mp3")
        })
        phrase = " ".join(query_words)
        splits = [(" ".join(query_words[:index]), " ".join(query_words[index:]))
                  for index in range(1, len(query_words))]
        matches = {}
        for file, name, size in files:
            display_title = _text(file.get("title"))
            stem = Path(name).stem
            if _CHAPTER_TITLE.match(display_title or stem) or _CHAPTER_TITLE.match(item_title):
                continue
            artist = _text(file.get("artist")) or item_artist
            titles = (display_title, stem, item_title if track_count == 1 else "")
            if any(_contains_phrase(title, phrase) for title in titles):
                rank = 2
            elif any(
                (_contains_phrase(title, first) and _contains_phrase(artist, last))
                or (_contains_phrase(artist, first) and _contains_phrase(title, last))
                for title in titles
                for first, last in splits
            ):
                rank = 1
            elif _contains_phrase(artist, phrase):
                rank = 0
            else:
                continue
            title = display_title or (item_title if track_count == 1 else stem) or stem
            recording = ArchiveRecording(
                identifier, name, title[:180], artist[:120], _duration(file.get("length")),
                size, (), "Internet Archive", 0,
            )
            hit = (rank, recording)
            key = file.get("original") or name
            if key not in matches or (rank, -size) > (matches[key][0], -matches[key][1].size):
                matches[key] = hit
        return list(matches.values())

    def get_remote_audio(self, track_id: str) -> RemoteAudio | None:
        recording = self._records.get(track_id) or self._online_records.get(track_id)
        if recording is None or recording.size >= _TELEGRAM_URL_AUDIO_LIMIT:
            return None
        return RemoteAudio(recording.audio_url, recording.title, recording.artist, recording.duration, recording.caption)

    async def download_audio(self, video_id: str) -> AudioAsset:
        if not video_id.startswith("ar_"):
            return await self._alternate_provider.download_audio(video_id)
        recording = self._records.get(video_id) or self._online_records.get(video_id)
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
        self._alternate_provider.cleanup(temp_dir)
