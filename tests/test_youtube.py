"""Unit tests for the isolated YouTube Audio vertical slice module."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import CallbackQuery, Message, User

from app.core.config import Settings
from app.core.loader import collect_module_commands
from app.modules.youtube.router import (
    _file_id_cache,
    build_results_keyboard,
    extract_youtube_query,
    handle_bare_youtube_trigger,
    handle_youtube_cancel,
    handle_youtube_download,
    handle_youtube_search,
    is_bare_youtube_trigger,
)
from app.modules.youtube.schemas import (
    BotBlockedError,
    DownloadedAudio,
    FileTooLargeError,
    VideoUnavailableError,
    YouTubeTrack,
    format_duration,
    is_valid_video_id,
    truncate_title,
)
from app.modules.youtube.service import YouTubeAudioService


class TestYouTubeHelpers(unittest.TestCase):
    def test_extract_youtube_query(self) -> None:
        self.assertEqual(extract_youtube_query("يوت انت عمري"), "انت عمري")
        self.assertEqual(extract_youtube_query("  يوت   فيروز سألوني الناس  "), "فيروز سألوني الناس")
        self.assertIsNone(extract_youtube_query("يوت "))
        self.assertIsNone(extract_youtube_query("يوت"))
        self.assertIsNone(extract_youtube_query("مرحبا يوت اغنية"))
        self.assertIsNone(extract_youtube_query(None))

    def test_bare_youtube_trigger(self) -> None:
        self.assertTrue(is_bare_youtube_trigger("يوت"))
        self.assertTrue(is_bare_youtube_trigger("  يوت   "))
        self.assertFalse(is_bare_youtube_trigger("يوت انت عمري"))
        self.assertFalse(is_bare_youtube_trigger("مرحبا"))
        self.assertFalse(is_bare_youtube_trigger(None))

    def test_collect_module_commands_includes_system_commands(self) -> None:
        commands = collect_module_commands()
        names = [c.command for c in commands]
        self.assertEqual(names, ["start", "ping", "help"])

    def test_format_duration_and_truncate_title(self) -> None:
        self.assertEqual(format_duration(625), "10:25")
        self.assertEqual(format_duration(3905), "1:05:05")
        self.assertEqual(format_duration(None), "--:--")
        self.assertEqual(truncate_title("Short Title", max_length=20), "Short Title")
        truncated = truncate_title("A" * 60, max_length=20)
        self.assertEqual(len(truncated), 20)
        self.assertTrue(truncated.endswith("…"))

    def test_video_id_validation(self) -> None:
        self.assertTrue(is_valid_video_id("dQw4w9WgXcQ"))
        self.assertFalse(is_valid_video_id("short"))
        self.assertFalse(is_valid_video_id("bad/char123"))

    def test_keyboard_buttons_and_callback_data_size(self) -> None:
        tracks = [
            YouTubeTrack(video_id="abcdefghijk", title="أم كلثوم - أنت عمري", duration_seconds=625),
            YouTubeTrack(video_id="12345678901", title="فيروز - كيفك إنت", duration_seconds=210),
            YouTubeTrack(video_id="ABCDEFGHIJK", title="صباح فخري - قدود حلبية", duration_seconds=480),
        ]
        kb = build_results_keyboard(tracks, requester_id=999999999999)
        self.assertEqual(len(kb.inline_keyboard), 4)
        self.assertEqual(kb.inline_keyboard[3][0].text, "إلغاء ❌")
        self.assertIn("(10:25)", kb.inline_keyboard[0][0].text)

        for row in kb.inline_keyboard:
            for btn in row:
                self.assertIsNotNone(btn.callback_data)
                self.assertLessEqual(len(btn.callback_data.encode("utf-8")), 64)


class TestYouTubeService(unittest.IsolatedAsyncioTestCase):
    async def test_search_uses_flat_ytsearch3_and_stages_cookies(self) -> None:
        captured_opts: list[dict[str, Any]] = []
        captured_exprs: list[str] = []

        class FakeYDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                captured_opts.append(opts)

            def __enter__(self) -> FakeYDL:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def extract_info(self, expr: str, download: bool = False) -> dict[str, Any]:
                self.assertFalse_flag = download
                captured_exprs.append(expr)
                return {
                    "entries": [
                        {"id": "dQw4w9WgXcQ", "title": "Song One", "duration": 212, "uploader": "Artist A"},
                        {"id": "invalid_channel", "title": "Skip Me", "duration": None},
                        {"id": "aBcDeFgHiJk", "title": "Song Two", "duration": 300, "channel": "Artist B"},
                    ]
                }

        with tempfile.TemporaryDirectory() as tmp:
            cookies = Path(tmp) / "cookies.txt"
            cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")

            service = YouTubeAudioService(cookies_path=str(cookies))
            with patch("app.modules.youtube.service.yt_dlp.YoutubeDL", FakeYDL):
                results = await service.search("انت عمري", limit=3)

            self.assertEqual(captured_exprs, ["ytsearch3:انت عمري"])
            self.assertTrue(captured_opts[0]["extract_flat"])
            self.assertIn("cookiefile", captured_opts[0])
            # Cookies should have been staged in a temp dir, not pointing directly at original file.
            self.assertNotEqual(captured_opts[0]["cookiefile"], str(cookies))
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0].video_id, "dQw4w9WgXcQ")
            self.assertEqual(results[0].duration_seconds, 212)

    async def test_download_rejects_files_exceeding_telegram_50mb_limit(self) -> None:
        class OversizedYDL:
            def __init__(self, _opts: dict[str, Any]) -> None:
                pass

            def __enter__(self) -> OversizedYDL:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
                if download:
                    raise AssertionError("Should not download files larger than Telegram 50 MB limit")
                return {
                    "id": "dQw4w9WgXcQ",
                    "title": "6 Hour Concert",
                    "duration": 21600,
                    "filesize": 60 * 1024 * 1024,
                    "is_live": False,
                }

        service = YouTubeAudioService()
        with patch("app.modules.youtube.service.yt_dlp.YoutubeDL", OversizedYDL):
            with self.assertRaises(FileTooLargeError):
                await service.download_audio("dQw4w9WgXcQ")

    async def test_download_rejects_live_streams(self) -> None:
        class LiveYDL:
            def __init__(self, _opts: dict[str, Any]) -> None:
                pass

            def __enter__(self) -> LiveYDL:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
                return {"id": "dQw4w9WgXcQ", "title": "Live Radio", "is_live": True}

        service = YouTubeAudioService()
        with patch("app.modules.youtube.service.yt_dlp.YoutubeDL", LiveYDL):
            with self.assertRaises(VideoUnavailableError):
                await service.download_audio("dQw4w9WgXcQ")

    async def test_download_produces_m4a_without_transcode_and_cleanup_removes_temp_dir(self) -> None:
        class DownloadYDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self._opts = opts
                self.extract_calls = 0

            def __enter__(self) -> DownloadYDL:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
                self.extract_calls += 1
                if download:
                    raise AssertionError("Should probe once and reuse process_ie_result")
                return {
                    "id": "dQw4w9WgXcQ",
                    "title": "أنت عمري",
                    "artist": "أم كلثوم",
                    "duration": 625,
                    "is_live": False,
                }

            def process_ie_result(self, info: dict[str, Any], download: bool = True) -> dict[str, Any]:
                if download:
                    outtmpl = str(self._opts["outtmpl"])
                    m4a_path = Path(outtmpl.replace("%(ext)s", "m4a"))
                    m4a_path.write_bytes(b"ftypM4A-fake-audio")
                return info

        service = YouTubeAudioService()
        with patch("app.modules.youtube.service.yt_dlp.YoutubeDL", DownloadYDL):
            audio = await service.download_audio("dQw4w9WgXcQ")

        try:
            self.assertTrue(audio.file_path.is_file())
            self.assertEqual(audio.file_path.suffix, ".m4a")
            self.assertEqual(audio.title, "أنت عمري")
            self.assertEqual(audio.performer, "أم كلثوم")
            self.assertEqual(audio.duration_seconds, 625)
        finally:
            service.cleanup(audio.temp_dir)

        self.assertFalse(audio.temp_dir.exists())


class TestYouTubeRouter(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        _file_id_cache.clear()

    def tearDown(self) -> None:
        _file_id_cache.clear()

    async def test_bare_trigger_handler_replies_prompt(self) -> None:
        msg = MagicMock(spec=Message)
        msg.text = "يوت"
        msg.reply = AsyncMock()

        await handle_bare_youtube_trigger(msg)
        msg.reply.assert_awaited_once_with("يوت شو !")

    async def test_search_handler_displays_inline_keyboard(self) -> None:
        settings = Settings(_env_file=None, bot_token="123456:ABC-DEF")  # type: ignore[call-arg]

        status_msg = MagicMock(spec=Message)
        status_msg.edit_text = AsyncMock()

        msg = MagicMock(spec=Message)
        msg.text = "يوت انت عمري"
        msg.from_user = MagicMock(spec=User, id=42)
        msg.reply = AsyncMock(return_value=status_msg)

        mock_service = MagicMock(spec=YouTubeAudioService)
        mock_service.search = AsyncMock(
            return_value=[
                YouTubeTrack(video_id="dQw4w9WgXcQ", title="أم كلثوم - أنت عمري", duration_seconds=625)
            ]
        )

        with patch("app.modules.youtube.router._get_service", return_value=mock_service):
            await handle_youtube_search(msg, settings=settings)

        msg.reply.assert_awaited_once_with("جاري البحث... 🔍")
        status_msg.edit_text.assert_awaited_once()
        edit_kwargs = status_msg.edit_text.await_args.kwargs
        self.assertIsNotNone(edit_kwargs["reply_markup"])

    async def test_cancel_restricts_other_users_and_allows_requester(self) -> None:
        # Non-requester blocked
        other_cb = MagicMock(spec=CallbackQuery)
        other_cb.data = "yt_cancel:42"
        other_cb.from_user = MagicMock(spec=User, id=99)
        other_cb.answer = AsyncMock()
        other_cb.message = MagicMock(spec=Message)
        other_cb.message.delete = AsyncMock()

        await handle_youtube_cancel(other_cb)
        other_cb.answer.assert_awaited_once()
        self.assertTrue(other_cb.answer.await_args.kwargs.get("show_alert"))
        other_cb.message.delete.assert_not_awaited()

        # Requester allowed
        owner_cb = MagicMock(spec=CallbackQuery)
        owner_cb.data = "yt_cancel:42"
        owner_cb.from_user = MagicMock(spec=User, id=42)
        owner_cb.answer = AsyncMock()
        owner_cb.message = MagicMock(spec=Message)
        owner_cb.message.delete = AsyncMock()

        await handle_youtube_cancel(owner_cb)
        owner_cb.message.delete.assert_awaited_once()

    async def test_download_sends_audio_and_always_cleans_up_temp_file(self) -> None:
        settings = Settings(_env_file=None, bot_token="123456:ABC-DEF")  # type: ignore[call-arg]

        temp_dir = Path(tempfile.mkdtemp(prefix="sahbna_yt_test_"))
        mp3_file = temp_dir / "dQw4w9WgXcQ.mp3"
        mp3_file.write_bytes(b"ID3test")

        audio = DownloadedAudio(
            file_path=mp3_file,
            temp_dir=temp_dir,
            title="أنت عمري",
            performer="أم كلثوم",
            duration_seconds=625,
        )

        status_msg = MagicMock(spec=Message)
        status_msg.bot = None
        status_msg.edit_text = AsyncMock()
        sent_msg = MagicMock(spec=Message)
        sent_msg.audio = MagicMock(file_id="CACHED_FILE_ID_123")
        status_msg.answer_audio = AsyncMock(return_value=sent_msg)
        status_msg.delete = AsyncMock()

        cb = MagicMock(spec=CallbackQuery)
        cb.data = "yt_dl:dQw4w9WgXcQ:42"
        cb.from_user = MagicMock(spec=User, id=42)
        cb.message = status_msg
        cb.answer = AsyncMock()

        real_cleanup = YouTubeAudioService.cleanup
        mock_service = MagicMock(spec=YouTubeAudioService)
        mock_service.download_audio = AsyncMock(return_value=audio)
        mock_service.cleanup = MagicMock(side_effect=real_cleanup)

        with patch("app.modules.youtube.router._get_service", return_value=mock_service):
            await handle_youtube_download(cb, settings=settings)

        status_msg.edit_text.assert_awaited_once_with("جاري التحميل... ⏳", reply_markup=None)
        status_msg.answer_audio.assert_awaited_once()
        audio_kwargs = status_msg.answer_audio.await_args.kwargs
        self.assertEqual(audio_kwargs["title"], "أنت عمري")
        self.assertEqual(audio_kwargs["performer"], "أم كلثوم")
        self.assertEqual(audio_kwargs["duration"], 625)
        status_msg.delete.assert_awaited_once()
        mock_service.cleanup.assert_called_once_with(temp_dir)
        self.assertFalse(temp_dir.exists())
        self.assertEqual(_file_id_cache.get("dQw4w9WgXcQ"), "CACHED_FILE_ID_123")

        # Second request hits file_id cache instantly with zero YouTube download!
        status_msg.answer_audio.reset_mock()
        mock_service.download_audio.reset_mock()
        with patch("app.modules.youtube.router._get_service", return_value=mock_service):
            await handle_youtube_download(cb, settings=settings)

        mock_service.download_audio.assert_not_awaited()
        status_msg.answer_audio.assert_awaited_once_with(audio="CACHED_FILE_ID_123")


if __name__ == "__main__":
    unittest.main()
