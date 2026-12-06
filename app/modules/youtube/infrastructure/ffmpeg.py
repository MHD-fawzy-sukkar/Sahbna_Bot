"""Fallback audio converter using ffmpeg only when a native Telegram-ready stream is unavailable."""

from __future__ import annotations

import subprocess
from pathlib import Path

from app.modules.youtube.domain.errors import DownloadFailedError

_NATIVE_EXTENSIONS = frozenset({".m4a", ".mp3"})


class FfmpegAudioConverter:
    """Return native m4a/mp3 or encode a fallback at a bitrate that fits Telegram."""

    def __init__(self, bitrate: str = "128k", timeout_seconds: int = 60) -> None:
        self._bitrate_kbps = int(bitrate.removesuffix("k"))
        self._timeout_seconds = timeout_seconds

    def ensure_telegram_audio(
        self, temp_dir: Path, video_id: str, duration: int | None, max_bytes: int
    ) -> Path:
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
        if source.suffix.lower() in _NATIVE_EXTENSIONS:
            return source

        target_mp3 = temp_dir / f"{video_id}.mp3"
        bitrate = self._bitrate_kbps
        if duration and duration > 0:
            budget_kbps = max_bytes * 8 * 95 // (100 * duration * 1000)
            bitrate = max(8, min(bitrate, budget_kbps))
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(source),
                    "-map",
                    "0:a:0",
                    "-codec:a",
                    "libmp3lame",
                    "-b:a",
                    f"{bitrate}k",
                    str(target_mp3),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self._timeout_seconds,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise DownloadFailedError("ffmpeg failed to convert fallback audio to mp3.") from exc

        if not target_mp3.is_file():
            raise DownloadFailedError("MP3 file was not produced after conversion.")
        return target_mp3
