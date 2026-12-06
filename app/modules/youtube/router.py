"""YouTube Audio module router: Arabic search trigger, inline selection, and MP3 delivery."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
from collections import OrderedDict

from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.core.config import Settings
from app.modules.youtube.schemas import (
    MAX_AUDIO_DURATION_SECONDS,
    BotBlockedError,
    DownloadedAudio,
    VideoTooLongError,
    VideoUnavailableError,
    YouTubeError,
    YouTubeTrack,
    format_duration,
    is_valid_video_id,
    truncate_title,
)
from app.modules.youtube.service import YouTubeAudioService

logger = logging.getLogger(__name__)
router = Router(name="youtube")

_TRIGGER_WORD = "يوت"
_TRIGGER_PREFIX = "يوت "
_CALLBACK_DOWNLOAD_PREFIX = "yt_dl:"
_CALLBACK_CANCEL_PREFIX = "yt_cancel:"
_DOWNLOAD_TIMEOUT_SECONDS = 90
_FILE_ID_CACHE_MAX = 500
_KNOWN_DURATIONS_MAX = 300

_service_cache: dict[str | None, YouTubeAudioService] = {}
_file_id_cache: OrderedDict[str, str] = OrderedDict()
_known_durations: OrderedDict[str, int] = OrderedDict()


def _cache_file_id(video_id: str, file_id: str) -> None:
    _file_id_cache[video_id] = file_id
    _file_id_cache.move_to_end(video_id)
    while len(_file_id_cache) > _FILE_ID_CACHE_MAX:
        _file_id_cache.popitem(last=False)


def _get_cached_file_id(video_id: str) -> str | None:
    file_id = _file_id_cache.get(video_id)
    if file_id is not None:
        _file_id_cache.move_to_end(video_id)
    return file_id


def _remember_duration(video_id: str, duration_seconds: int | None) -> None:
    if duration_seconds is None:
        return
    _known_durations[video_id] = duration_seconds
    _known_durations.move_to_end(video_id)
    while len(_known_durations) > _KNOWN_DURATIONS_MAX:
        _known_durations.popitem(last=False)


def _get_service(settings: Settings | None) -> YouTubeAudioService:
    """Return a shared YouTubeAudioService instance (preserves download concurrency semaphore)."""
    cookies_path = settings.yt_cookies_path if settings is not None else None
    service = _service_cache.get(cookies_path)
    if service is None:
        service = YouTubeAudioService(cookies_path=cookies_path)
        _service_cache[cookies_path] = service
    return service


def is_bare_youtube_trigger(text: str | None) -> bool:
    """Return True if the message is only the bare word 'يوت' without a search query."""
    if not text:
        return False
    return text.strip().casefold() == _TRIGGER_WORD


def extract_youtube_query(text: str | None) -> str | None:
    """Extract the search query if text starts with 'يوت ' (trimmed, case-insensitive)."""
    if not text:
        return None
    trimmed = text.strip()
    if not trimmed.casefold().startswith(_TRIGGER_PREFIX):
        return None
    query = trimmed[len(_TRIGGER_PREFIX) :].strip()
    return query or None


def build_results_keyboard(
    tracks: list[YouTubeTrack],
    requester_id: int,
) -> InlineKeyboardMarkup:
    """Build an inline keyboard with up to 3 track buttons plus a Cancel button."""
    rows: list[list[InlineKeyboardButton]] = []
    for track in tracks[:3]:
        label = f"{truncate_title(track.title)} ({format_duration(track.duration_seconds)})"
        callback_data = f"{_CALLBACK_DOWNLOAD_PREFIX}{track.video_id}:{requester_id}"
        rows.append([InlineKeyboardButton(text=label, callback_data=callback_data)])

    rows.append(
        [
            InlineKeyboardButton(
                text="إلغاء ❌",
                callback_data=f"{_CALLBACK_CANCEL_PREFIX}{requester_id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text.func(is_bare_youtube_trigger))
async def handle_bare_youtube_trigger(message: Message) -> None:
    """Prompt the user playfully when they send only 'يوت' without a query."""
    await message.reply("يوت شو !")


@router.message(F.text.func(lambda text: extract_youtube_query(text) is not None))
async def handle_youtube_search(
    message: Message,
    settings: Settings | None = None,
) -> None:
    """Search YouTube for the top 3 matches and present an inline selection menu."""
    query = extract_youtube_query(message.text)
    if not query:
        return

    requester_id = message.from_user.id if message.from_user else 0
    status_msg = await message.reply("جاري البحث... 🔍")
    service = _get_service(settings)

    try:
        tracks = await service.search(query, limit=3)
    except YouTubeError:
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text("تعذّر البحث في يوتيوب حالياً، حاول مرة أخرى لاحقاً ❌.")
        return

    if not tracks:
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text("لم أجد نتائج مطابقة لبحثك ❌.")
        return

    for track in tracks:
        _remember_duration(track.video_id, track.duration_seconds)

    keyboard = build_results_keyboard(tracks, requester_id=requester_id)
    safe_query = html.escape(query)
    with contextlib.suppress(TelegramBadRequest):
        await status_msg.edit_text(
            f"نتائج البحث عن: <b>{safe_query}</b>\nاختر المقطع المطلوب 🎵:",
            reply_markup=keyboard,
        )


@router.callback_query(F.data.startswith(_CALLBACK_CANCEL_PREFIX))
async def handle_youtube_cancel(callback: CallbackQuery) -> None:
    """Cancel a pending YouTube search menu (restricted to the original requester)."""
    raw_requester = (callback.data or "")[len(_CALLBACK_CANCEL_PREFIX) :]
    try:
        requester_id = int(raw_requester)
    except ValueError:
        await callback.answer("طلب غير صالح.", show_alert=True)
        return

    if requester_id != 0 and callback.from_user.id != requester_id:
        await callback.answer("هذا الزر مخصص لصاحب الطلب فقط.", show_alert=True)
        return

    await callback.answer("تم الإلغاء")
    if isinstance(callback.message, Message):
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            with contextlib.suppress(TelegramBadRequest):
                await callback.message.edit_text("تم الإلغاء ❌", reply_markup=None)


@router.callback_query(F.data.startswith(_CALLBACK_DOWNLOAD_PREFIX))
async def handle_youtube_download(
    callback: CallbackQuery,
    settings: Settings | None = None,
) -> None:
    """Download the selected YouTube audio as 128kbps MP3, send it, and delete temp files."""
    payload = (callback.data or "")[len(_CALLBACK_DOWNLOAD_PREFIX) :]
    parts = payload.split(":")
    if len(parts) != 2:
        await callback.answer("بيانات الطلب غير صالحة.", show_alert=True)
        return

    video_id, raw_requester = parts
    try:
        requester_id = int(raw_requester)
    except ValueError:
        await callback.answer("بيانات الطلب غير صالحة.", show_alert=True)
        return

    if not is_valid_video_id(video_id):
        await callback.answer("معرّف الفيديو غير صالح.", show_alert=True)
        return

    if requester_id != 0 and callback.from_user.id != requester_id:
        await callback.answer("هذا الطلب يخص مستخدماً آخر.", show_alert=True)
        return

    if not isinstance(callback.message, Message):
        await callback.answer("الرسالة لم تعد متاحة.", show_alert=True)
        return

    await callback.answer()
    status_msg = callback.message

    # Fast-path 1: Instant delivery if this video was already uploaded to Telegram before.
    cached_file_id = _get_cached_file_id(video_id)
    if cached_file_id is not None:
        try:
            await status_msg.answer_audio(audio=cached_file_id)
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.delete()
            return
        except TelegramBadRequest:
            _file_id_cache.pop(video_id, None)

    # Fast-path 2: Reject known >15m videos immediately without calling yt-dlp.
    known_duration = _known_durations.get(video_id)
    if known_duration is not None and known_duration > MAX_AUDIO_DURATION_SECONDS:
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text(
                "عذراً، المقطع أطول من 15 دقيقة ولا يمكن تحميله ⏱️.",
                reply_markup=None,
            )
        return

    with contextlib.suppress(TelegramBadRequest):
        await status_msg.edit_text("جاري التحميل... ⏳", reply_markup=None)

    if status_msg.bot is not None:
        with contextlib.suppress(Exception):
            await status_msg.bot.send_chat_action(status_msg.chat.id, ChatAction.UPLOAD_DOCUMENT)

    service = _get_service(settings)
    audio: DownloadedAudio | None = None

    try:
        audio = await asyncio.wait_for(
            service.download_audio(video_id),
            timeout=_DOWNLOAD_TIMEOUT_SECONDS,
        )
        sent = await status_msg.answer_audio(
            audio=FSInputFile(audio.file_path),
            title=audio.title,
            performer=audio.performer,
            duration=audio.duration_seconds,
        )
        if isinstance(sent, Message) and sent.audio is not None:
            _cache_file_id(video_id, sent.audio.file_id)
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.delete()
    except TimeoutError:
        logger.warning("YouTube download timed out", extra={"video_id": video_id})
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text("استغرق التحميل وقتاً طويلاً جداً، جرّب مقطعاً أقصر ⏱️.")
    except VideoTooLongError:
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text("عذراً، المقطع أطول من 15 دقيقة ولا يمكن تحميله ⏱️.")
    except VideoUnavailableError:
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text(
                "عذراً، هذا المقطع غير متاح للتحميل (قد يكون بثاً مباشراً أو خاصاً) ❌."
            )
    except BotBlockedError:
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text(
                "يوتيوب طلب تأكيد (حظر سيرفر) 🔒 — يرجى إضافة أو تحديث ملف cookies.txt على Render."
            )
    except YouTubeError:
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text("تعذّر تحميل الصوت من يوتيوب حالياً، حاول لاحقاً ❌.")
    finally:
        if audio is not None:
            service.cleanup(audio.temp_dir)
