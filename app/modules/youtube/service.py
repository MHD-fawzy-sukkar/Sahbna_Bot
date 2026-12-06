"""Async YouTube search and MP3 extraction service powered by yt-dlp + ffmpeg."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

import yt_dlp
from yt_dlp.utils import DownloadError

from app.modules.youtube.schemas import (
    MAX_TELEGRAM_AUDIO_BYTES,
    BotBlockedError,
    DownloadedAudio,
    DownloadFailedError,
    FileTooLargeError,
    VideoUnavailableError,
    YouTubeTrack,
    is_valid_video_id,
)

logger = logging.getLogger(__name__)

_MAX_CONCURRENT_DOWNLOADS = 2  # Protects 512 MB RAM containers from OOM
_DEFAULT_COOKIE_CANDIDATES: tuple[Path, ...] = (
    Path("/etc/secrets/cookies.txt"),
    Path("cookies.txt"),
)
_YOUTUBE_AUTH_COOKIE_NAMES = frozenset({"SAPISID", "__Secure-3PSID", "LOGIN_INFO", "SID"})


def _inspect_cookies_file(path: Path) -> dict[str, Any]:
    """Return safe, non-sensitive diagnostics about a cookies file for troubleshooting."""
    info: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "readable": os.access(path, os.R_OK),
    }
    if not (info["exists"] and info["readable"]):
        return info

    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        info["read_error"] = type(exc).__name__
        return info

    stripped = raw.lstrip()
    lines = [line for line in raw.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    tab_lines = [line for line in lines if "\t" in line]

    found_auth_names: set[str] = set()
    has_youtube_domain = False
    for line in tab_lines:
        parts = line.split("\t")
        if len(parts) >= 6:
            domain = parts[0].lower()
            cookie_name = parts[5].strip()
            if "youtube.com" in domain:
                has_youtube_domain = True
                if cookie_name in _YOUTUBE_AUTH_COOKIE_NAMES:
                    found_auth_names.add(cookie_name)

    info.update(
        {
            "size_bytes": len(raw.encode("utf-8")),
            "looks_like_json": stripped.startswith("[") or stripped.startswith("{"),
            "netscape_cookie_lines": len(tab_lines),
            "has_youtube_domain": has_youtube_domain,
            "has_youtube_auth_cookies": bool(found_auth_names),
        }
    )
    return info


def _is_bot_detection_error(message: str) -> bool:
    lowered = message.lower()
    return (
        "sign in to confirm" in lowered
        or "not a bot" in lowered
        or "confirm you’re not a bot" in lowered
        or "confirm you're not a bot" in lowered
    )


class YouTubeAudioService:
    """Isolated service handling non-blocking YouTube search and MP3 extraction."""

    def __init__(
        self,
        cookies_path: str | None = None,
        max_file_bytes: int = MAX_TELEGRAM_AUDIO_BYTES,
        max_concurrent_downloads: int = _MAX_CONCURRENT_DOWNLOADS,
    ) -> None:
        self._cookies_path = cookies_path
        self._max_file_bytes = max_file_bytes
        self._download_semaphore = asyncio.Semaphore(max_concurrent_downloads)

    def _resolve_cookies_path(self) -> Path | None:
        """Return an existing readable cookies file path from config, env, or Render secret paths."""
        raw_path = self._cookies_path or os.getenv("YT_COOKIES_PATH")
        if raw_path:
            candidate = Path(raw_path).expanduser()
            if candidate.is_file() and os.access(candidate, os.R_OK):
                return candidate
            logger.warning(
                "YT_COOKIES_PATH configured but file is missing or unreadable",
                extra=_inspect_cookies_file(candidate),
            )
            return None

        for candidate in _DEFAULT_COOKIE_CANDIDATES:
            if candidate.is_file():
                if os.access(candidate, os.R_OK):
                    return candidate
                logger.warning(
                    "Default cookies file exists but is unreadable by current user",
                    extra=_inspect_cookies_file(candidate),
                )
        return None

    @staticmethod
    def _create_temp_dir() -> Path:
        """Create a unique per-request directory under /tmp (or OS temp dir on Windows)."""
        posix_tmp = Path("/tmp")
        base_dir = posix_tmp if posix_tmp.is_dir() and os.access(posix_tmp, os.W_OK) else Path(tempfile.gettempdir())
        temp_dir = base_dir / f"sahbna_yt_{uuid.uuid4().hex}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        return temp_dir

    @staticmethod
    def cleanup(temp_dir: Path | None) -> None:
        """Idempotently remove a temporary download directory and its contents."""
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def _build_base_opts(self, writable_cookies_file: Path | None = None) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "socket_timeout": 20,
            "retries": 2,
            "source_address": "0.0.0.0",  # Force IPv4 to avoid flagged cloud IPv6 ranges
        }
        if writable_cookies_file is not None:
            opts["cookiefile"] = str(writable_cookies_file)
        return opts

    def _stage_cookies(self, temp_dir: Path, *, log_diagnostics: bool = False) -> Path | None:
        """Copy cookies.txt into the temp dir so read-only secret mounts never fail on write-back."""
        source = self._resolve_cookies_path()
        if source is None:
            if log_diagnostics:
                logger.info("No cookies.txt loaded for YouTube download")
            return None
        if log_diagnostics:
            logger.info("Loaded YouTube cookies file", extra=_inspect_cookies_file(source))
        staged = temp_dir / "cookies.txt"
        shutil.copyfile(source, staged)
        return staged

    async def search(self, query: str, limit: int = 3) -> list[YouTubeTrack]:
        """Search YouTube asynchronously and return up to `limit` flat video results."""
        cleaned_query = query.strip()
        if not cleaned_query:
            return []
        return await asyncio.to_thread(self._search_sync, cleaned_query, limit)

    def _search_sync(self, query: str, limit: int) -> list[YouTubeTrack]:
        temp_dir = self._create_temp_dir()
        try:
            staged_cookies = self._stage_cookies(temp_dir)
            opts = self._build_base_opts(staged_cookies)
            opts.update(
                {
                    "extract_flat": True,
                    "skip_download": True,
                }
            )

            search_expr = f"ytsearch{limit}:{query}"
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(search_expr, download=False)

            entries = (info or {}).get("entries") or []
            results: list[YouTubeTrack] = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                video_id = str(entry.get("id") or "").strip()
                if not is_valid_video_id(video_id):
                    continue
                title = str(entry.get("title") or "Untitled").strip()
                raw_duration = entry.get("duration")
                duration = int(raw_duration) if isinstance(raw_duration, (int, float)) else None
                uploader = entry.get("uploader") or entry.get("channel")
                results.append(
                    YouTubeTrack(
                        video_id=video_id,
                        title=title,
                        duration_seconds=duration,
                        uploader=str(uploader).strip() if uploader else None,
                    )
                )
                if len(results) >= limit:
                    break

            return results
        except DownloadError as exc:
            logger.warning("YouTube search failed", extra={"query": query, "error": str(exc)})
            raise DownloadFailedError("YouTube search failed.") from exc
        finally:
            self.cleanup(temp_dir)

    async def download_audio(self, video_id: str) -> DownloadedAudio:
        """Validate duration and download/convert a YouTube video to a 128kbps MP3 file.

        The caller MUST invoke `cleanup(audio.temp_dir)` in a `finally:` block after sending.
        If an error occurs inside this method, the temp directory is cleaned up automatically.
        """
        if not is_valid_video_id(video_id):
            raise VideoUnavailableError("Invalid YouTube video ID.")

        async with self._download_semaphore:
            return await asyncio.to_thread(self._download_audio_sync, video_id)

    def _download_audio_sync(self, video_id: str) -> DownloadedAudio:
        url = f"https://www.youtube.com/watch?v={video_id}"
        temp_dir = self._create_temp_dir()
        try:
            staged_cookies = self._stage_cookies(temp_dir, log_diagnostics=True)

            # Smart single-pass format selector:
            # - Songs up to ~50 min -> 128kbps native .m4a (zero ffmpeg transcode).
            # - Long tracks (1h-2h+) -> automatically picks lower-bitrate native .m4a (<49 MB, still zero transcode).
            output_template = str(temp_dir / f"{video_id}.%(ext)s")
            dl_opts = self._build_base_opts(staged_cookies)
            dl_opts.update(
                {
                    "format": (
                        "bestaudio[ext=m4a][filesize<49M]/"
                        "bestaudio[ext=m4a][filesize_approx<49M]/"
                        "bestaudio[filesize<49M]/"
                        "bestaudio[filesize_approx<49M]/"
                        "worstaudio[ext=m4a]/"
                        "worstaudio/best"
                    ),
                    "outtmpl": output_template,
                    "concurrent_fragment_downloads": 4,
                }
            )

            with yt_dlp.YoutubeDL(dl_opts) as ydl:
                # 1) Probe metadata once (avoids running Deno JS challenge twice).
                meta = ydl.extract_info(url, download=False)
                if not isinstance(meta, dict):
                    raise VideoUnavailableError("Could not read video metadata.")

                if meta.get("is_live"):
                    raise VideoUnavailableError("Live streams cannot be downloaded.")

                estimated_size = meta.get("filesize") or meta.get("filesize_approx")
                if isinstance(estimated_size, (int, float)) and estimated_size > self._max_file_bytes:
                    raise FileTooLargeError("Selected audio stream exceeds Telegram 50 MB limit.")

                raw_duration = meta.get("duration")
                duration_seconds = int(raw_duration) if isinstance(raw_duration, (int, float)) else None

                # 2) Reuse extracted metadata to download immediately without a second extract_info call.
                dl_info = ydl.process_ie_result(meta, download=True) or meta

            audio_path = self._resolve_or_convert_audio(temp_dir, video_id)

            if audio_path.stat().st_size > self._max_file_bytes:
                raise FileTooLargeError("Audio file exceeds Telegram 50 MB limit.")

            title = str(dl_info.get("track") or dl_info.get("title") or video_id).strip()
            performer = str(
                dl_info.get("artist")
                or dl_info.get("creator")
                or dl_info.get("uploader")
                or dl_info.get("channel")
                or "YouTube"
            ).strip()

            final_duration = dl_info.get("duration")
            resolved_duration = (
                int(final_duration)
                if isinstance(final_duration, (int, float))
                else duration_seconds
            )

            return DownloadedAudio(
                file_path=audio_path,
                temp_dir=temp_dir,
                title=title,
                performer=performer,
                duration_seconds=resolved_duration,
            )
        except (FileTooLargeError, VideoUnavailableError, BotBlockedError, DownloadFailedError):
            self.cleanup(temp_dir)
            raise
        except DownloadError as exc:
            self.cleanup(temp_dir)
            err_msg = str(exc)
            logger.warning("yt-dlp download failed", extra={"video_id": video_id, "error": err_msg})
            if _is_bot_detection_error(err_msg):
                raise BotBlockedError("YouTube blocked this server IP; valid cookies.txt required.") from exc
            raise DownloadFailedError("Failed to download audio from YouTube.") from exc
        except Exception:
            self.cleanup(temp_dir)
            raise

    @staticmethod
    def _resolve_or_convert_audio(temp_dir: Path, video_id: str) -> Path:
        """Return native m4a/mp3 directly (zero CPU overhead), or transcode fallback formats to 128k mp3."""
        for ext in ("m4a", "mp3"):
            direct = temp_dir / f"{video_id}.{ext}"
            if direct.is_file():
                return direct

        candidates = [
            p
            for p in temp_dir.iterdir()
            if p.is_file() and p.name != "cookies.txt" and not p.name.endswith(".part")
        ]
        if not candidates:
            raise DownloadFailedError("Audio file was not produced after download.")

        source = candidates[0]
        if source.suffix.lower() in {".m4a", ".mp3"}:
            return source

        target_mp3 = temp_dir / f"{video_id}.mp3"
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(source),
                    "-vn",
                    "-codec:a",
                    "libmp3lame",
                    "-b:a",
                    "128k",
                    str(target_mp3),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise DownloadFailedError("ffmpeg failed to convert audio to mp3.") from exc

        if not target_mp3.is_file():
            raise DownloadFailedError("MP3 file was not produced after conversion.")
        return target_mp3
