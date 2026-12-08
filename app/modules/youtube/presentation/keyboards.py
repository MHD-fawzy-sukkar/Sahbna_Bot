"""Inline keyboard builders and compact callback_data codecs (< 64 bytes)."""

from __future__ import annotations

from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.modules.youtube.domain.entities import (
    YouTubeTrack,
    format_duration,
    is_valid_track_id,
    truncate_title,
)

CALLBACK_DOWNLOAD_PREFIX = "yt_dl:"
CALLBACK_CANCEL_PREFIX = "yt_cancel:"


@dataclass(frozen=True, slots=True)
class DownloadCallbackPayload:
    video_id: str
    requester_id: int


def build_results_keyboard(
    tracks: list[YouTubeTrack],
    requester_id: int,
) -> InlineKeyboardMarkup:
    """Build up to 3 track selection buttons plus a Cancel button."""
    rows: list[list[InlineKeyboardButton]] = []
    for track in tracks[:3]:
        label = f"{truncate_title(track.title)} ({format_duration(track.duration_seconds)})"
        if track.can_download:
            source = {"archive": " · الأرشيف", "jamendo": " · Jamendo"}.get(track.source, "")
            callback_data = f"{CALLBACK_DOWNLOAD_PREFIX}{track.video_id}:{requester_id}"
            button = InlineKeyboardButton(text=label + source, callback_data=callback_data)
        else:
            button = InlineKeyboardButton(text=label + " · افتح الأرشيف ↗", url=track.url)
        rows.append([button])

    rows.append(
        [
            InlineKeyboardButton(
                text="إلغاء ❌",
                callback_data=f"{CALLBACK_CANCEL_PREFIX}{requester_id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def parse_cancel_callback(data: str | None) -> int | None:
    """Parse `yt_cancel:<requester_id>` and return requester_id, or None if invalid."""
    if not data or not data.startswith(CALLBACK_CANCEL_PREFIX):
        return None
    try:
        return int(data[len(CALLBACK_CANCEL_PREFIX) :])
    except ValueError:
        return None


def parse_download_callback(data: str | None) -> DownloadCallbackPayload | None:
    """Parse `yt_dl:<video_id>:<requester_id>` and validate its fields."""
    if not data or not data.startswith(CALLBACK_DOWNLOAD_PREFIX):
        return None
    parts = data[len(CALLBACK_DOWNLOAD_PREFIX) :].split(":")
    if len(parts) != 2:
        return None
    video_id, raw_requester = parts
    if not is_valid_track_id(video_id):
        return None
    try:
        requester_id = int(raw_requester)
    except ValueError:
        return None
    return DownloadCallbackPayload(video_id=video_id, requester_id=requester_id)
