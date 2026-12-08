"""High-speed, low-RAM yt-dlp infrastructure adapter implementing AudioProviderPort."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import yt_dlp
from yt_dlp.utils import DownloadError

from app.modules.youtube.domain.entities import (
    MAX_TELEGRAM_AUDIO_BYTES,
    AudioAsset,
    DownloadMetrics,
    YouTubeTrack,
    is_valid_video_id,
)
from app.modules.youtube.domain.errors import (
    BotBlockedError,
    DownloadFailedError,
    FileTooLargeError,
    VideoUnavailableError,
)
from app.modules.youtube.infrastructure.cookies import CookieResolver, inspect_cookies_file
from app.modules.youtube.infrastructure.ffmpeg import FfmpegAudioConverter

logger = logging.getLogger(__name__)

_MAX_CONCURRENT_DOWNLOADS = 1  # Serialized for 512 MB RAM container safety (prevents OOM kills)


def _is_bot_detection_error(message: str) -> bool:
    lowered = message.lower()
    return (
        "sign in to confirm" in lowered
        or "not a bot" in lowered
        or "confirm you’re not a bot" in lowered
        or "confirm you're not a bot" in lowered
    )


def _can_retry_extraction(error: DownloadError) -> bool:
    message = str(error).lower()
    return _is_bot_detection_error(message) or any(
        reason in message for reason in (
            "requested format is not available",
            "no video formats found",
            "sign in",
            "login required",
            "private video",
            "http error 403",
            "http error 429",
        )
    )


class YtDlpAudioProvider:
    """Implements `AudioProviderPort` using single-pass yt-dlp + native HTTPS m4a extraction."""

    def __init__(
        self,
        cookie_resolver: CookieResolver | None = None,
        converter: FfmpegAudioConverter | None = None,
        max_file_bytes: int = MAX_TELEGRAM_AUDIO_BYTES,
        max_concurrent_downloads: int = _MAX_CONCURRENT_DOWNLOADS,
    ) -> None:
        self._cookie_resolver = cookie_resolver or CookieResolver()
        self._converter = converter or FfmpegAudioConverter()
        self._max_file_bytes = max_file_bytes
        self._semaphore = asyncio.Semaphore(max_concurrent_downloads)

    @staticmethod
    def _create_temp_dir() -> Path:
        posix_tmp = Path("/tmp")
        base_dir = (
            posix_tmp
            if posix_tmp.is_dir() and os.access(posix_tmp, os.W_OK)
            else Path(tempfile.gettempdir())
        )
        temp_dir = base_dir / f"sahbna_yt_{uuid.uuid4().hex}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        return temp_dir

    def cleanup(self, temp_dir: Path | None) -> None:
        """Idempotently remove a temporary download directory."""
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @staticmethod
    def _build_base_opts(writable_cookies_file: Path | None = None) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "socket_timeout": 15,
            "concurrent_fragment_downloads": 4,
            "retries": 1,
            "extractor_retries": 1,
            "fragment_retries": 1,
            "js_runtimes": {"deno": {}, "node": {}},
            "source_address": "0.0.0.0",  # Force IPv4 to avoid flagged cloud IPv6 ranges
            "extractor_args": {
                "youtube": {
                    # Skip HLS manifests & translated subtitles: faster probe, guarantees HTTPS streams
                    "skip": ["hls", "translated_subs"],
                }
            },
        }
        if writable_cookies_file is not None:
            opts["cookiefile"] = str(writable_cookies_file)
        return opts

    async def search(self, query: str, limit: int = 3) -> list[YouTubeTrack]:
        """Run fast flat metadata search (`ytsearchN`) off the event loop."""
        return await asyncio.to_thread(self._search_sync, query, limit)

    def _search_sync(self, query: str, limit: int) -> list[YouTubeTrack]:
        temp_dir = self._create_temp_dir()
        try:
            staged_cookies = self._cookie_resolver.stage_writable_copy(temp_dir)
            opts = self._build_base_opts(staged_cookies)
            opts.update({"extract_flat": True, "skip_download": True})

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)

            entries = (info or {}).get("entries") or []
            tracks: list[YouTubeTrack] = []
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
                tracks.append(
                    YouTubeTrack(
                        video_id=video_id,
                        title=title,
                        duration_seconds=duration,
                        uploader=str(uploader).strip() if uploader else None,
                    )
                )
                if len(tracks) >= limit:
                    break
            return tracks
        except DownloadError as exc:
            logger.warning("YouTube search failed", extra={"query": query, "error": str(exc)})
            raise DownloadFailedError("YouTube search failed.") from exc
        finally:
            self.cleanup(temp_dir)

    async def download_audio(self, video_id: str) -> AudioAsset:
        """Download audio serialized via semaphore to keep peak container RAM safely under 512 MB."""
        if not is_valid_video_id(video_id):
            raise VideoUnavailableError("Invalid YouTube video ID.")

        queued_at = time.perf_counter()
        await self._semaphore.acquire()
        queue_ms = int((time.perf_counter() - queued_at) * 1000)
        cancelled = threading.Event()
        worker = asyncio.create_task(
            asyncio.to_thread(self._download_audio_sync, video_id, cancelled, queue_ms)
        )

        def finish(task: asyncio.Task[AudioAsset]) -> None:
            self._semaphore.release()
            if not task.cancelled() and task.exception() is None and cancelled.is_set():
                self.cleanup(task.result().temp_dir)

        worker.add_done_callback(finish)
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled.set()
            if worker.done() and not worker.cancelled() and worker.exception() is None:
                self.cleanup(worker.result().temp_dir)
            raise

    def _format_selector(self) -> str:
        # Compare both size fields. An unknown size is allowed only as a last resort.
        fits = f"[filesize<?{self._max_file_bytes}][filesize_approx<?{self._max_file_bytes}]"
        return (
            f"bestaudio[protocol=https][ext=m4a][filesize<{self._max_file_bytes}]{fits}/"
            f"bestaudio[protocol=https][ext=m4a][filesize_approx<{self._max_file_bytes}]{fits}/"
            f"bestaudio[protocol=https][ext=m4a]{fits}/"
            f"worstaudio[protocol^=m3u8][ext=mp4]{fits}/"
            f"bestaudio[protocol=https]{fits}/"
            f"worstaudio{fits}/worstaudio"
        )

    def _extract_audio(
        self, session: ExitStack, url: str, video_id: str, options: dict[str, Any],
        staged_cookies: Path | None, cancelled: threading.Event, *, try_mobile: bool,
    ) -> tuple[yt_dlp.YoutubeDL, dict[str, Any], str]:
        fallback_clients = ("tv_downgraded", "default", "web") if staged_cookies else ("default",)
        clients = ("mobile", *fallback_clients) if try_mobile else fallback_clients
        last_error: DownloadError | None = None
        for index, client in enumerate(clients):
            if cancelled.is_set():
                raise DownloadFailedError("Download cancelled.")
            attempt_opts = options
            if client != "default":
                player_clients = ["android", "ios"] if client == "mobile" else [client]
                youtube_args = {**options["extractor_args"]["youtube"], "player_client": player_clients}
                if client == "mobile":
                    youtube_args["player_skip"] = ["webpage", "initial_data"]
                elif client == "tv_downgraded":
                    youtube_args["player_skip"] = ["initial_data"]
                attempt_opts = {
                    **options,
                    "extractor_args": {"youtube": youtube_args},
                }
                if client != "mobile":
                    attempt_opts["cookiefile"] = str(staged_cookies)

            started = time.perf_counter()
            if client != "mobile":
                logger.info(
                    "Starting YouTube fallback extraction",
                    extra={"video_id": video_id, "client": client, "cookies_loaded": "cookiefile" in attempt_opts},
                )
            ydl = session.enter_context(yt_dlp.YoutubeDL(attempt_opts))
            try:
                metadata = ydl.extract_info(url, download=False)
            except DownloadError as exc:
                mobile_unavailable = client == "mobile" and "this video is unavailable" in str(exc).lower()
                if index == len(clients) - 1 or not (_can_retry_extraction(exc) or mobile_unavailable):
                    raise
                last_error = exc
                session.close()
                continue
            except UnboundLocalError as exc:
                # yt-dlp 2026.12.6 can leave this variable unset in the explicit web client.
                if client != "web" or last_error is None or "new_player_ytcfg" not in str(exc):
                    raise
                logger.warning(
                    "YouTube web fallback failed in yt-dlp",
                    extra={"video_id": video_id, "error_type": type(exc).__name__},
                )
                raise last_error from exc
            finally:
                logger.info(
                    "YouTube extraction attempt",
                    extra={
                        "video_id": video_id, "client": client,
                        "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    },
                )
            return ydl, metadata, client
        raise DownloadFailedError("No YouTube extraction attempt completed.")

    def _download_audio_sync(
        self, video_id: str, cancelled: threading.Event, queue_ms: int
    ) -> AudioAsset:
        url = f"https://www.youtube.com/watch?v={video_id}"
        temp_dir = self._create_temp_dir()
        phase = "extract"
        started = time.perf_counter()
        cookie_diagnostics = {}
        try:
            def check_progress(status: dict[str, Any]) -> None:
                if cancelled.is_set():
                    raise DownloadFailedError("Download cancelled.")
                downloaded = status.get("downloaded_bytes") or 0
                if downloaded > self._max_file_bytes:
                    raise FileTooLargeError("Audio exceeds Telegram's upload size limit.")

            dl_opts = self._build_base_opts()
            # Keep HLS audio available when YouTube provides no usable direct stream.
            dl_opts["extractor_args"]["youtube"]["skip"] = ["translated_subs"]
            dl_opts.update(
                {
                    "format": self._format_selector(),
                    "outtmpl": str(temp_dir / f"{video_id}.%(ext)s"),
                    "progress_hooks": [check_progress],
                    "skip_unavailable_fragments": False,
                    "no_warnings": False,
                }
            )

            probe_sec = transfer_sec = 0.0
            with ExitStack() as session:
                cookies = self._cookie_resolver.stage_writable_copy(temp_dir)
                if cookies is not None:
                    cookie_diagnostics = inspect_cookies_file(cookies)
                for try_mobile in (True, False):
                    phase = "extract"
                    probe_started = time.perf_counter()
                    ydl, meta, client = self._extract_audio(
                        session, url, video_id, dl_opts, cookies, cancelled, try_mobile=try_mobile,
                    )
                    probe_sec += time.perf_counter() - probe_started

                    if not isinstance(meta, dict):
                        raise VideoUnavailableError("Could not read video metadata.")
                    if meta.get("is_live"):
                        raise VideoUnavailableError("Live streams cannot be downloaded.")

                    estimated_size = meta.get("filesize") or meta.get("filesize_approx")
                    if isinstance(estimated_size, (int, float)) and estimated_size > self._max_file_bytes:
                        raise FileTooLargeError("Selected audio stream exceeds Telegram 50 MB limit.")

                    phase = "download"
                    check_progress({})
                    logger.info(
                        "YouTube audio format selected",
                        extra={
                            "video_id": video_id,
                            "client": client,
                            "format_id": meta.get("format_id"),
                            "protocol": meta.get("protocol"),
                            "ext": meta.get("ext"),
                        },
                    )
                    transfer_started = time.perf_counter()
                    try:
                        dl_info = ydl.process_ie_result(meta, download=True) or meta
                    except DownloadError as exc:
                        if client != "mobile" or not _can_retry_extraction(exc):
                            raise
                        logger.info("YouTube mobile stream rejected; trying fallback", extra={"video_id": video_id})
                        session.close()
                        for partial in temp_dir.glob(f"{video_id}.*"):
                            partial.unlink()
                    else:
                        break
                    finally:
                        transfer_sec += time.perf_counter() - transfer_started

            phase = "convert"
            convert_started = time.perf_counter()
            check_progress({})
            raw_duration = dl_info.get("duration") or meta.get("duration")
            duration_seconds = int(raw_duration) if isinstance(raw_duration, (int, float)) else None
            audio_path = self._converter.ensure_telegram_audio(
                temp_dir, video_id, duration_seconds, self._max_file_bytes,
                codec=dl_info.get("acodec") or meta.get("acodec"),
            )
            size_bytes = audio_path.stat().st_size
            if size_bytes > self._max_file_bytes:
                raise FileTooLargeError("Audio file exceeds Telegram 50 MB limit.")

            metrics = DownloadMetrics(
                probe_ms=int(probe_sec * 1000),
                download_ms=int(transfer_sec * 1000),
                format_id=str(meta.get("format_id") or "unknown"),
                extension=audio_path.suffix.lstrip("."),
                protocol=str(meta.get("protocol") or "unknown"),
                size_bytes=size_bytes,
            )
            logger.info(
                "YouTube audio downloaded",
                extra={
                    "video_id": video_id,
                    "queue_ms": queue_ms,
                    "probe_ms": metrics.probe_ms,
                    "download_ms": metrics.download_ms,
                    "convert_ms": int((time.perf_counter() - convert_started) * 1000),
                    "format_id": metrics.format_id,
                    "ext": metrics.extension,
                    "protocol": metrics.protocol,
                    "size_mb": round(size_bytes / (1024 * 1024), 2),
                },
            )

            title = str(dl_info.get("track") or dl_info.get("title") or video_id).strip()
            performer = str(
                dl_info.get("artist")
                or dl_info.get("creator")
                or dl_info.get("uploader")
                or dl_info.get("channel")
                or "YouTube"
            ).strip()

            return AudioAsset(
                file_path=audio_path,
                temp_dir=temp_dir,
                title=title,
                performer=performer,
                duration_seconds=duration_seconds,
                metrics=metrics,
            )
        except (FileTooLargeError, VideoUnavailableError, BotBlockedError, DownloadFailedError) as exc:
            self.cleanup(temp_dir)
            logger.warning(
                "YouTube audio processing stopped",
                extra={
                    "video_id": video_id,
                    "phase": phase,
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    "error": str(exc),
                },
            )
            raise
        except DownloadError as exc:
            self.cleanup(temp_dir)
            err_msg = str(exc)
            bot_blocked = _is_bot_detection_error(err_msg)
            has_auth_cookies = cookie_diagnostics.get("has_youtube_auth_cookies", False)
            logger.warning(
                "yt-dlp download failed",
                extra={
                    "video_id": video_id,
                    "phase": phase,
                    "queue_ms": queue_ms,
                    "elapsed_ms": int((time.perf_counter() - started) * 1000),
                    "bot_blocked": bot_blocked,
                    "cookies_loaded": cookie_diagnostics.get("exists", False),
                    "has_youtube_auth_cookies": has_auth_cookies,
                    "error": err_msg.split("https://", 1)[0].strip(),
                },
            )
            if bot_blocked:
                raise BotBlockedError(
                    "YouTube requested server verification.",
                    has_auth_cookies=has_auth_cookies,
                ) from exc
            raise DownloadFailedError("Failed to download audio from YouTube.") from exc
        except Exception:
            self.cleanup(temp_dir)
            raise
