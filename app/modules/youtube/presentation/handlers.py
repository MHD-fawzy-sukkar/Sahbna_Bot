"""Thin aiogram presentation handlers delegating business logic to application use cases."""

from __future__ import annotations

import contextlib
import html
import logging
import time

from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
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
    extract_youtube_query,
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


class YouTubeHandlers:
    """Presentation controller binding Telegram events to YouTube application use cases."""

    def __init__(
        self,
        search_use_case: SearchTracksUseCase,
        fetch_use_case: FetchAudioUseCase,
    ) -> None:
        self._search = search_use_case
        self._fetch = fetch_use_case

    def register(self, router: Router) -> None:
        """Bind all message and callback handlers to the provided aiogram Router."""
        router.message(F.text.func(is_bare_youtube_trigger))(self.handle_bare_trigger)
        router.message(F.text.func(lambda text: extract_youtube_query(text) is not None))(
            self.handle_search
        )
        router.callback_query(F.data.startswith(CALLBACK_CANCEL_PREFIX))(self.handle_cancel)
        router.callback_query(F.data.startswith(CALLBACK_DOWNLOAD_PREFIX))(self.handle_download)

    async def handle_bare_trigger(self, message: Message) -> None:
        """Respond playfully when the user sends only 'يوت' without a search term."""
        await message.reply("يوت شو !")

    async def handle_search(self, message: Message) -> None:
        """Search top 3 YouTube results and render an inline selection keyboard."""
        query = extract_youtube_query(message.text)
        if not query:
            return

        requester_id = message.from_user.id if message.from_user else 0
        status_msg = await message.reply("جاري البحث... 🔍")

        try:
            tracks = await self._search.execute(query, limit=3)
        except YouTubeError:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text("تعذّر البحث في يوتيوب حالياً، حاول مرة أخرى لاحقاً ❌.")
            return

        if not tracks:
            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text("لم أجد نتائج مطابقة لبحثك ❌.")
            return

        keyboard = build_results_keyboard(tracks, requester_id=requester_id)
        safe_query = html.escape(query)
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text(
                f"نتائج البحث عن: <b>{safe_query}</b>\nاختر المقطع المطلوب 🎵:",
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

        await callback.answer()
        status_msg = callback.message

        # Fast path: instant delivery from Telegram file_id cache.
        cached_file_id = self._fetch.get_cached_file_id(payload.video_id)
        if cached_file_id is not None:
            try:
                await status_msg.answer_audio(audio=cached_file_id)
                with contextlib.suppress(TelegramBadRequest):
                    await status_msg.delete()
                return
            except TelegramBadRequest:
                self._fetch.invalidate_cache(payload.video_id)

        with contextlib.suppress(TelegramBadRequest):
            await status_msg.edit_text("جاري التحميل... ⏳", reply_markup=None)

        asset: AudioAsset | None = None
        try:
            asset = await self._fetch.download_fresh(payload.video_id)

            with contextlib.suppress(TelegramBadRequest):
                await status_msg.edit_text("جاري الرفع إلى تيليغرام... 📤", reply_markup=None)

            if status_msg.bot is not None:
                with contextlib.suppress(Exception):
                    await status_msg.bot.send_chat_action(
                        status_msg.chat.id, ChatAction.UPLOAD_DOCUMENT
                    )

            t_upload_start = time.perf_counter()
            sent = await status_msg.answer_audio(
                audio=FSInputFile(asset.file_path),
                title=asset.title,
                performer=asset.performer,
                duration=asset.duration_seconds,
            )
            upload_ms = int((time.perf_counter() - t_upload_start) * 1000)
            logger.info(
                "Telegram audio upload complete",
                extra={"video_id": payload.video_id, "upload_ms": upload_ms},
            )

            if isinstance(sent, Message) and sent.audio is not None:
                self._fetch.remember_file_id(payload.video_id, sent.audio.file_id)

            with contextlib.suppress(TelegramBadRequest):
                await status_msg.delete()
        except TimeoutError:
            logger.warning("YouTube download timed out", extra={"video_id": payload.video_id})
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
            if asset is not None:
                self._fetch.cleanup_asset(asset.temp_dir)
