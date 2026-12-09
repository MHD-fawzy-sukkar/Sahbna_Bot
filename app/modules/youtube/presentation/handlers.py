"""Thin aiogram presentation handlers delegating business logic to application use cases."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import time
from weakref import WeakValueDictionary

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, FSInputFile, Message

from app.modules.youtube.application.use_cases import (
    FetchAudioUseCase,
    SearchTracksUseCase,
)
from app.modules.youtube.domain.entities import AudioAsset
from app.modules.youtube.domain.errors import (
    BotBlockedError,
    FileTooLargeError,
    VideoUnavailableError,
    YouTubeError,
)
from app.modules.youtube.presentation.filters import (
    extract_archive_query,
    extract_jamendo_query,
    extract_youtube_query,
    extract_youtube_video_id,
    is_bare_youtube_trigger,
)
from app.modules.youtube.presentation.keyboards import (
    CALLBACK_CANCEL_PREFIX,
    CALLBACK_DOWNLOAD_PREFIX,
    build_results_keyboard,
    parse_cancel_callback,
    parse_download_callback,
)

logger = logging.getLogger(__name__)
_VOICE_FILE_ID_PREFIX = "voice:"
_ARCHIVE_FILE_ID_PREFIX = "archive:"


class YouTubeHandlers:
    """Presentation controller binding Telegram events to YouTube application use cases."""

    def __init__(
        self,
        search_use_case: SearchTracksUseCase,
        fetch_use_case: FetchAudioUseCase,
        archive_search_use_case: SearchTracksUseCase | None = None,
        jamendo_search_use_case: SearchTracksUseCase | None = None,
    ) -> None:
        self._search = search_use_case
        self._fetch = fetch_use_case
        self._archive_search = archive_search_use_case
        self._jamendo_search = jamendo_search_use_case
        self._delivery_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def register(self, router: Router) -> None:
        """Bind all message and callback handlers to the provided aiogram Router."""
        router.message(F.text.func(is_bare_youtube_trigger))(self.handle_bare_trigger)
        router.message(F.text.func(lambda text: extract_youtube_query(text) is not None))(
            self.handle_search
        )
        router.message(F.text.func(lambda text: (text or "").strip() == "بحث"))(
            self.handle_bare_archive_trigger
        )
        router.message(F.text.func(lambda text: extract_archive_query(text) is not None))(
            self.handle_archive_search
        )
        router.message(F.text.func(lambda text: (text or "").strip() == "جيم"))(
            self.handle_bare_jamendo_trigger
        )
        router.message(F.text.func(lambda text: extract_jamendo_query(text) is not None))(
            self.handle_jamendo_search
        )
        router.callback_query(F.data.startswith(CALLBACK_CANCEL_PREFIX))(self.handle_cancel)
        router.callback_query(F.data.startswith(CALLBACK_DOWNLOAD_PREFIX))(self.handle_download)

    async def handle_bare_trigger(self, message: Message) -> None:
        """Respond playfully when the user sends only 'يوت' without a search term."""
        await message.reply("يوت شو !")

    async def handle_bare_archive_trigger(self, message: Message) -> None:
        await message.reply("اكتب: بحث اسم الأغنية أو الفنان 🎵")

    async def handle_bare_jamendo_trigger(self, message: Message) -> None:
        await message.reply("اكتب: جيم اسم الأغنية أو الفنان 🎵")

    async def handle_search(self, message: Message) -> None:
        """Find up to three tracks and render their inline selection buttons."""
        query = extract_youtube_query(message.text)
        if not query:
            return

        video_id = extract_youtube_video_id(query)
        if video_id:
            started = time.perf_counter()
            status_msg = await message.reply("جاري التحميل... ⏳")
            await self._deliver_with_lock(status_msg, video_id, started, already_waiting=True)
            return

        await self._render_search(message, query, self._search, "youtube")

    async def handle_archive_search(self, message: Message) -> None:
        query = extract_archive_query(message.text)
        if query and self._archive_search is not None:
            await self._render_search(message, query, self._archive_search, "archive")

    async def handle_jamendo_search(self, message: Message) -> None:
        query = extract_jamendo_query(message.text)
        if query and self._jamendo_search is not None:
            await self._render_search(message, query, self._jamendo_search, "jamendo")

    async def _render_search(
        self, message: Message, query: str, search: SearchTracksUseCase, source: str,
    ) -> None:
        source_label = {"youtube": "يوتيوب", "archive": "الأرشيف", "jamendo": "Jamendo"}[source]
        requester_id = message.from_user.id if message.from_user else 0
        status_msg = await message.reply("جاري البحث... 🔍")

        search_started = time.perf_counter()
        try:
            tracks = await search.execute(query, limit=3)
        except YouTubeError as exc:
            logger.warning("Music search failed", extra={"source": source, "error": str(exc)})
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text(f"تعذّر البحث في {source_label} حالياً، حاول مرة أخرى لاحقاً ❌.")
            return

        logger.info(
            "Music search completed",
            extra={"source": source, "result_count": len(tracks),
                   "search_ms": round((time.perf_counter() - search_started) * 1000)},
        )
        if not tracks:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text(f"ما لقيت تسجيل مطابق وقابل للإرسال من {source_label}.")
            return

        keyboard = build_results_keyboard(tracks, requester_id=requester_id)
        safe_query = html.escape(query)
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text(
                f"نتائج {source_label} عن: <b>{safe_query}</b>\nاختر المقطع المطلوب 🎵:",
                reply_markup=keyboard,
            )

    async def handle_cancel(self, callback: CallbackQuery) -> None:
        """Cancel a search menu (restricted to the original requester)."""
        requester_id = parse_cancel_callback(callback.data)
        if requester_id is None:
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

    async def handle_download(self, callback: CallbackQuery) -> None:
        """Deliver cached or freshly downloaded audio with live status updates and guaranteed cleanup."""
        payload = parse_download_callback(callback.data)
        if payload is None:
            await callback.answer("بيانات الطلب غير صالحة.", show_alert=True)
            return

        if payload.requester_id != 0 and callback.from_user.id != payload.requester_id:
            await callback.answer("هذا الطلب يخص مستخدماً آخر.", show_alert=True)
            return

        if not isinstance(callback.message, Message):
            await callback.answer("الرسالة لم تعد متاحة.", show_alert=True)
            return

        started = time.perf_counter()
        await callback.answer()
        await self._deliver_with_lock(callback.message, payload.video_id, started)

    async def _deliver_with_lock(
        self, status_msg: Message, video_id: str, started: float, *, already_waiting: bool = False
    ) -> None:
        lock = self._delivery_locks.setdefault(video_id, asyncio.Lock())
        async with lock:
            await self._deliver_audio(status_msg, video_id, started, already_waiting=already_waiting)

    async def _deliver_audio(
        self, status_msg: Message, video_id: str, started: float, *, already_waiting: bool
    ) -> None:
        # Fast path: instant delivery from Telegram file_id cache.
        cache_started = time.perf_counter()
        cached_file_id = await self._fetch.get_cached_file_id(video_id)
        cache_lookup_sec = time.perf_counter() - cache_started
        logger.info(
            "Telegram audio cache lookup",
            extra={"video_id": video_id, "cached": cached_file_id is not None,
                   "cache_lookup_sec": round(cache_lookup_sec, 3)},
        )
        if cached_file_id is not None:
            upload_started = time.perf_counter()
            try:
                if cached_file_id.startswith(_VOICE_FILE_ID_PREFIX):
                    sent = await status_msg.answer_voice(
                        voice=cached_file_id.removeprefix(_VOICE_FILE_ID_PREFIX)
                    )
                elif cached_file_id.startswith(_ARCHIVE_FILE_ID_PREFIX):
                    audio_id, _, caption = cached_file_id.removeprefix(_ARCHIVE_FILE_ID_PREFIX).partition(":")
                    sent = await status_msg.answer_audio(audio=audio_id, caption=caption, parse_mode=None)
                else:
                    sent = await status_msg.answer_audio(audio=cached_file_id)
                self._log_delivery(
                    video_id, started, cached=True, upload_sec=time.perf_counter() - upload_started,
                    download_sec=0.0, file_size_mb=self._telegram_file_size_mb(sent),
                )
                with contextlib.suppress(TelegramBadRequest):
                    await status_msg.delete()
                return
            except TelegramBadRequest as exc:
                # Only discard a cached ID when Telegram specifically rejects the file.
                if not any(reason in str(exc).lower() for reason in (
                    "wrong file identifier", "file_id not found", "invalid file id",
                )):
                    await self._show_delivery_error(status_msg, video_id, exc, upload_started)
                    return
                await self._fetch.invalidate_cache(video_id, cached_file_id)
            except TelegramAPIError as exc:
                await self._show_delivery_error(status_msg, video_id, exc, upload_started)
                return

        if not already_waiting:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text("جاري التحميل... ⏳", reply_markup=None)

        asset: AudioAsset | None = None
        try:
            remote = self._fetch.get_remote_audio(video_id)
            if remote is not None:
                upload_started = time.perf_counter()
                try:
                    sent = await status_msg.answer_audio(
                        audio=remote.url,
                        title=remote.title,
                        performer=remote.performer,
                        duration=remote.duration_seconds,
                        caption=remote.caption,
                        parse_mode=None,
                    )
                except TelegramBadRequest:
                    # Telegram can reject a source URL or redirect. Use the same
                    # recording via the bot's regular multipart upload.
                    logger.info("Telegram declined archive URL", extra={"track_id": video_id})
                except TelegramAPIError as exc:
                    await self._show_delivery_error(status_msg, video_id, exc, upload_started)
                    return
                else:
                    await self._finish_delivery(
                        status_msg, video_id, started, upload_started, sent,
                        title=remote.title, caption=remote.caption, download_sec=0.0,
                    )
                    return

            download_started = time.perf_counter()
            asset = await self._fetch.download_fresh(video_id)
            fetch_sec = time.perf_counter() - download_started
            metrics = asset.metrics
            download_sec = (metrics.probe_ms + metrics.download_ms) / 1000 if metrics else fetch_sec
            file_size_mb = None
            with contextlib.suppress(OSError):
                size = metrics.size_bytes if metrics else asset.file_path.stat().st_size
                file_size_mb = round(size / 1_000_000, 3)
            logger.info(
                "Telegram audio ready for upload",
                extra={"video_id": video_id, "download_sec": round(download_sec, 3),
                       "fetch_sec": round(fetch_sec, 3), "file_size_mb": file_size_mb},
            )

            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text("جاري الرفع إلى تيليغرام... 📤", reply_markup=None)

            t_upload_start = time.perf_counter()
            try:
                if asset.file_path.suffix.lower() == ".ogg":
                    sent = await status_msg.answer_voice(
                        voice=FSInputFile(asset.file_path),
                        duration=asset.duration_seconds,
                        caption=asset.title[:1024],
                        parse_mode=None,
                    )
                else:
                    caption_options = (
                        {"caption": asset.caption, "parse_mode": None} if asset.caption else {}
                    )
                    sent = await status_msg.answer_audio(
                        audio=FSInputFile(asset.file_path),
                        title=asset.title,
                        performer=asset.performer,
                        duration=asset.duration_seconds,
                        **caption_options,
                    )
            except TelegramAPIError as exc:
                await self._show_delivery_error(status_msg, video_id, exc, t_upload_start)
                return
            await self._finish_delivery(
                status_msg, video_id, started, t_upload_start, sent,
                title=asset.title, caption=asset.caption, download_sec=download_sec, file_size_mb=file_size_mb,
            )
        except TimeoutError:
            logger.warning("YouTube download timed out", extra={"video_id": video_id})
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text("انتهت مهلة التحميل، جرّب مرة ثانية ⏱️.")
        except FileTooLargeError:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text(
                    "عذراً، حجم الصوت يتجاوز حد تيليغرام (50 MB) ولا يمكن إرساله ❌."
                )
        except VideoUnavailableError:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text(
                    "عذراً، هذا التسجيل غير متاح للتحميل ❌."
                )
        except BotBlockedError as exc:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text(
                    "يوتيوب طلب تأكيد من السيرفر رغم وجود جلسة دخول 🔒."
                    if exc.has_auth_cookies else
                    "يوتيوب طلب تأكيد من السيرفر 🔒. يلزم ملف cookies.txt من جلسة يوتيوب مسجّلة الدخول."
                )
        except YouTubeError:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text("تعذّر تحميل التسجيل حالياً، حاول لاحقاً ❌.")
        finally:
            if asset is not None:
                self._fetch.cleanup_asset(video_id, asset.temp_dir)

    async def _finish_delivery(
        self, status_msg: Message, track_id: str, started: float, upload_started: float,
        sent: Message, *, title: str, caption: str | None, download_sec: float,
        file_size_mb: float | None = None,
    ) -> None:
        self._log_delivery(
            track_id, started, cached=False,
            upload_sec=time.perf_counter() - upload_started, download_sec=download_sec,
            file_size_mb=file_size_mb if file_size_mb is not None else self._telegram_file_size_mb(sent),
        )
        if isinstance(sent, Message):
            if sent.audio is not None:
                audio_id = sent.audio.file_id
                if caption:
                    audio_id = f"{_ARCHIVE_FILE_ID_PREFIX}{audio_id}:{caption}"
                await self._fetch.remember_file_id(track_id, audio_id, title)
            elif sent.voice is not None:
                await self._fetch.remember_file_id(track_id, f"{_VOICE_FILE_ID_PREFIX}{sent.voice.file_id}", title)
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.delete()

    @staticmethod
    def _telegram_file_size_mb(sent: Message) -> float | None:
        if not isinstance(sent, Message):
            return None
        media = sent.audio or sent.voice
        size = media.file_size if media is not None else None
        return round(size / 1_000_000, 3) if isinstance(size, int) else None

    @staticmethod
    def _log_delivery(
        video_id: str, started: float, *, cached: bool, upload_sec: float,
        download_sec: float, file_size_mb: float | None,
    ) -> None:
        logger.info(
            "Telegram audio delivered",
            extra={
                "video_id": video_id,
                "cached": cached,
                "download_sec": round(download_sec, 3),
                "upload_sec": round(upload_sec, 3),
                "upload_ms": int(upload_sec * 1000),
                "file_size_mb": file_size_mb,
                "click_to_send_ms": int((time.perf_counter() - started) * 1000),
            },
        )

    @staticmethod
    async def _show_delivery_error(
        status_msg: Message, video_id: str, error: TelegramAPIError, upload_started: float,
    ) -> None:
        logger.warning(
            "Telegram audio delivery failed",
            extra={"video_id": video_id, "error_type": type(error).__name__,
                   "upload_sec": round(time.perf_counter() - upload_started, 3)},
        )
        with contextlib.suppress(TelegramAPIError):
            await status_msg.edit_text("تعذّر إرسال الصوت إلى تيليغرام. جرّب مرة ثانية ❌.")
