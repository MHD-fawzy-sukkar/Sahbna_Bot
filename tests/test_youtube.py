"""Clean Architecture unit tests for the isolated YouTube Audio vertical slice."""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendAudio
from aiogram.types import CallbackQuery, FSInputFile, Message, User
from yt_dlp.utils import DownloadError

from app.core.loader import collect_module_commands
from app.modules.youtube.application.use_cases import (
    FetchAudioUseCase,
    SearchTracksUseCase,
)
from app.modules.youtube.domain.entities import (
    AudioAsset,
    RemoteAudio,
    YouTubeTrack,
    format_duration,
    is_valid_video_id,
    truncate_title,
)
from app.modules.youtube.domain.errors import (
    BotBlockedError,
    DownloadFailedError,
    FileTooLargeError,
    VideoUnavailableError,
)
from app.modules.youtube.infrastructure.cache import InMemoryFileIdCache
from app.modules.youtube.infrastructure.archive_provider import ArchiveAudioProvider
from app.modules.youtube.infrastructure.cookies import CookieResolver, inspect_cookies_file
from app.modules.youtube.infrastructure.ffmpeg import FfmpegAudioConverter
from app.modules.youtube.infrastructure.jamendo_provider import JamendoAudioProvider
from app.modules.youtube.infrastructure.ytdlp_provider import YtDlpAudioProvider
from app.modules.youtube.presentation.filters import (
    extract_archive_query,
    extract_youtube_query,
    extract_youtube_video_id,
    is_bare_youtube_trigger,
)
from app.modules.youtube.presentation.handlers import YouTubeHandlers
from app.modules.youtube.presentation.keyboards import (
    build_results_keyboard,
    parse_cancel_callback,
    parse_download_callback,
)


class TestDomainAndPresentationHelpers(unittest.TestCase):
    def test_extract_youtube_query(self) -> None:
        self.assertEqual(extract_youtube_query("يوت انت عمري"), "انت عمري")
        self.assertEqual(extract_youtube_query("  يوت   فيروز سألوني الناس  "), "فيروز سألوني الناس")
        self.assertIsNone(extract_youtube_query("يوت "))
        self.assertIsNone(extract_youtube_query("يوت"))
        self.assertIsNone(extract_youtube_query("مرحبا يوت اغنية"))
        self.assertIsNone(extract_youtube_query(None))
        self.assertIsNone(extract_youtube_query("بحث انت عمري"))
        self.assertEqual(extract_archive_query("  بحث انت عمري  "), "انت عمري")
        self.assertIsNone(extract_archive_query("يوت انت عمري"))

    def test_bare_youtube_trigger(self) -> None:
        self.assertTrue(is_bare_youtube_trigger("يوت"))
        self.assertTrue(is_bare_youtube_trigger("  يوت   "))
        self.assertFalse(is_bare_youtube_trigger("يوت انت عمري"))
        self.assertFalse(is_bare_youtube_trigger("مرحبا"))
        self.assertFalse(is_bare_youtube_trigger(None))

    def test_video_links_resolve_only_to_valid_youtube_ids(self) -> None:
        for url in (
            "https://youtu.be/Vj35pfKvF08?si=share",
            "https://music.youtube.com/watch?v=Vj35pfKvF08&list=PL123",
            "www.youtube.com/shorts/Vj35pfKvF08",
        ):
            with self.subTest(url=url):
                self.assertEqual(extract_youtube_video_id(url), "Vj35pfKvF08")
        for url in (
            "https://youtube.com.evil.example/watch?v=Vj35pfKvF08",
            "https://youtube.com@evil.example/watch?v=Vj35pfKvF08",
            "https://www.youtube.com/playlist?list=PL123",
            "https://youtu.be/invalid",
        ):
            with self.subTest(url=url):
                self.assertIsNone(extract_youtube_video_id(url))

    def test_collect_module_commands_includes_system_commands(self) -> None:
        names = [c.command for c in collect_module_commands()]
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

    def test_keyboard_buttons_and_callback_codec(self) -> None:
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

        parsed_dl = parse_download_callback("yt_dl:abcdefghijk:999999999999")
        self.assertIsNotNone(parsed_dl)
        assert parsed_dl is not None
        self.assertEqual(parsed_dl.video_id, "abcdefghijk")
        self.assertEqual(parsed_dl.requester_id, 999999999999)
        self.assertIsNone(parse_download_callback("yt_dl:bad:42"))
        self.assertEqual(parse_cancel_callback("yt_cancel:42"), 42)
        self.assertIsNone(parse_cancel_callback("yt_cancel:abc"))


class TestInfrastructureAdapters(unittest.IsolatedAsyncioTestCase):
    async def test_archive_search_resolves_arabic_and_uses_live_archive_for_unknown_titles(self) -> None:
        youtube = MagicMock(search=AsyncMock(return_value=[]))
        provider = ArchiveAudioProvider(youtube)
        archive_results = await provider.search("رَمْل المَايَة")
        youtube.search.assert_not_awaited()
        self.assertTrue(archive_results)
        self.assertTrue(all(track.source == "archive" for track in archive_results))
        self.assertTrue(archive_results[0].url.startswith("https://archive.org/details/"))

        payload = parse_download_callback(
            build_results_keyboard(archive_results, requester_id=42).inline_keyboard[0][0].callback_data
        )
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload.video_id, archive_results[0].video_id)
        self.assertEqual(payload.requester_id, 42)

        with patch.object(provider, "_search_online", return_value=[]) as online:
            self.assertEqual(await provider.search("قارئة الفنجان"), [])
            online.assert_awaited_once_with("قارئة الفنجان", ["قارئه", "الفنجان"], 3)
        youtube.search.assert_not_awaited()

    async def test_classic_titles_match_the_specific_recordings(self) -> None:
        youtube = MagicMock(search=AsyncMock(return_value=[]))
        provider = ArchiveAudioProvider(youtube)
        long_version = (await provider.search("انت عمري ام كلثوم ساعة"))[0]
        self.assertEqual((long_version.uploader, long_version.duration_seconds), ("أم كلثوم", 3630))
        self.assertIn("المغرب 1968", long_version.title)
        short_version = (await provider.search("الهوى سلطان جورج وسوف"))[0]
        self.assertEqual((short_version.uploader, short_version.duration_seconds), ("جورج وسوف", 412))
        self.assertEqual(short_version.title, "الهوى سلطان")
        remote = provider.get_remote_audio(short_version.video_id)
        self.assertIsNotNone(remote)
        assert remote is not None
        self.assertTrue(remote.url.endswith("/06.El.Hawa.Sultan.mp3"))
        fairuz = (await provider.search("سالوني الناس فيروز"))[0]
        self.assertEqual((fairuz.uploader, fairuz.duration_seconds), ("فيروز", 210))
        youtube.search.assert_not_awaited()

    async def test_online_archive_excludes_oversize_and_partial_phrase_matches(self) -> None:
        provider = ArchiveAudioProvider(MagicMock())
        response = AsyncMock()
        response.raise_for_status = MagicMock()
        response.json.return_value = {
            "metadata": {"title": "تسجيلات متنوعة"},
            "files": [
                {"name": "lecture.mp3", "title": "في صباح يوم الجمعة وليلة السبت", "size": "1000000"},
                {"name": "chapter.mp3", "title": "84 باب: فضل من صلى في يوم وليلة", "size": "1000000"},
                {"name": "original.mp3", "title": "في يوم وليلة", "size": "137710234"},
                {"name": "copy.mp3", "original": "original.mp3", "title": "في يوم وليلة",
                 "size": "9000000", "length": "3442"},
            ],
        }
        with patch("app.modules.youtube.infrastructure.archive_provider.aiohttp.ClientSession") as client:
            session = client.return_value.__aenter__.return_value
            session.get = MagicMock()
            session.get.return_value.__aenter__.return_value = response
            with patch.object(provider, "_search_items", return_value=["archive-item"]):
                [track] = await provider.search("في يوم وليلة")

        self.assertEqual(track.duration_seconds, 3442)
        button = build_results_keyboard([track], requester_id=42).inline_keyboard[0][0]
        self.assertIsNone(button.url)
        self.assertEqual(parse_download_callback(button.callback_data).video_id, track.video_id)
        self.assertTrue(provider.get_remote_audio(track.video_id).url.endswith("/copy.mp3"))

    async def test_archive_compares_song_and_artist_as_separate_phrases(self) -> None:
        provider = ArchiveAudioProvider(MagicMock())
        response = AsyncMock()
        response.raise_for_status = MagicMock()
        response.json.return_value = {
            "metadata": {"creator": "وردة الجزائرية"},
            "files": [{"name": "concert.mp3", "title": "في يوم وليلة تسجيل الحفلة", "size": "9000000"}],
        }
        session = MagicMock()
        session.get.return_value.__aenter__.return_value = response
        [(rank, track)] = await provider._read_item(session, "archive-item", ["في", "يوم", "وليله", "ورده"])

        self.assertEqual(rank, 1)
        self.assertEqual(track.filename, "concert.mp3")

    def test_mp4_audio_is_remuxed_without_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / "abcdefghijk.mp4"
            target = directory / "abcdefghijk.m4a"
            source.write_bytes(b"mp4")
            converter = FfmpegAudioConverter()

            def write_output(_source: Path, output: Path, _options: list[str]) -> None:
                output.write_bytes(b"m4a")

            with patch.object(converter, "_run_ffmpeg", side_effect=write_output) as run:
                result = converter.ensure_telegram_audio(directory, "abcdefghijk", 3499, 49_000_000)

            self.assertEqual(result, target)
            run.assert_called_once_with(source, target, ["-c:a", "copy"])

    async def test_in_memory_cache_lru_eviction(self) -> None:
        cache = InMemoryFileIdCache(max_entries=2)
        await cache.set("aaaaaaaaaaa", "f1", "One")
        await cache.set("bbbbbbbbbbb", "f2", "Two")
        self.assertEqual(await cache.get("aaaaaaaaaaa"), "f1")
        await cache.set("ccccccccccc", "f3", "Three")
        self.assertIsNone(await cache.get("bbbbbbbbbbb"))
        await cache.invalidate("aaaaaaaaaaa", "older")
        self.assertEqual(await cache.get("aaaaaaaaaaa"), "f1")
        await cache.invalidate("aaaaaaaaaaa", "f1")
        self.assertIsNone(await cache.get("aaaaaaaaaaa"))

    async def test_file_id_cache_survives_restart_and_keeps_recent_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audio.sqlite3"
            cache = InMemoryFileIdCache(max_entries=2, path=path)
            await cache.set("aaaaaaaaaaa", "f1", "One")
            await cache.set("bbbbbbbbbbb", "f2", "Two")
            await cache.get("aaaaaaaaaaa")
            await cache.set("ccccccccccc", "f3", "Three")

            reopened = InMemoryFileIdCache(max_entries=2, path=path)
            self.assertEqual(await reopened.get("aaaaaaaaaaa"), "f1")
            self.assertIsNone(await reopened.get("bbbbbbbbbbb"))
            await reopened.invalidate("ccccccccccc", "f3")
            self.assertIsNone(await InMemoryFileIdCache(path=path).get("ccccccccccc"))

    async def test_cancelled_download_holds_slot_and_cleans_late_result(self) -> None:
        provider = YtDlpAudioProvider()
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "late"
            directory.mkdir()

            def download(*_args: object) -> AudioAsset:
                loop.call_soon_threadsafe(started.set)
                release.wait(timeout=5)
                return AudioAsset(directory / "audio.m4a", directory, "Track", "Artist", 60)

            with patch.object(provider, "_download_audio_sync", side_effect=download):
                task = asyncio.create_task(provider.download_audio("aaaaaaaaaaa"))
                try:
                    await asyncio.wait_for(started.wait(), timeout=3)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    with self.assertRaises(TimeoutError):
                        await asyncio.wait_for(provider.download_audio("bbbbbbbbbbb"), timeout=0.1)
                finally:
                    release.set()

                async with asyncio.timeout(3):
                    while directory.exists():
                        await asyncio.sleep(0.01)

    def test_cookie_diagnostics_detects_netscape_and_auth_cookies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cookies = Path(tmp) / "cookies.txt"
            cookies.write_text(
                "# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\tdummy\n"
                "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tdummy\n",
                encoding="utf-8",
            )
            diag = inspect_cookies_file(cookies)
            self.assertTrue(diag["exists"])
            self.assertTrue(diag["readable"])
            self.assertFalse(diag["looks_like_json"])
            self.assertTrue(diag["has_youtube_domain"])
            self.assertTrue(diag["has_youtube_auth_cookies"])

    def test_cookie_resolver_stages_multiline_railway_secret(self) -> None:
        contents = "\ufeff# Netscape HTTP Cookie File\r\n.youtube.com\tTRUE\t/\tTRUE\t0\tPREF\ttest\r\n"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"YT_COOKIES_PATH": str(Path(tmp) / "missing.txt"), "YT_COOKIES_TXT": contents}
        ):
            staged = CookieResolver().stage_writable_copy(Path(tmp))
            self.assertEqual(staged, Path(tmp) / "cookies.txt")
            self.assertEqual(staged.read_bytes(), contents.lstrip("\ufeff").encode("utf-8"))

    def test_cookie_resolver_does_not_stage_json_cookie_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            os.environ, {"YT_COOKIES_PATH": "", "YT_COOKIES_TXT": "[]"}
        ), self.assertLogs("app.modules.youtube.infrastructure.cookies", level="WARNING"):
            self.assertIsNone(CookieResolver().stage_writable_copy(Path(tmp)))
            self.assertFalse((Path(tmp) / "cookies.txt").exists())

    async def test_provider_search_skips_hls_and_stages_cookies(self) -> None:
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

            provider = YtDlpAudioProvider(cookie_resolver=CookieResolver(str(cookies)))
            with patch("app.modules.youtube.infrastructure.ytdlp_provider.yt_dlp.YoutubeDL", FakeYDL):
                results = await provider.search("انت عمري", limit=3)

            self.assertEqual(captured_exprs, ["ytsearch3:انت عمري"])
            self.assertTrue(captured_opts[0]["extract_flat"])
            self.assertIn("hls", captured_opts[0]["extractor_args"]["youtube"]["skip"])
            self.assertNotEqual(captured_opts[0]["cookiefile"], str(cookies))
            self.assertEqual(len(results), 2)

    async def test_provider_rejects_oversized_and_live_streams(self) -> None:
        class OversizedYDL:
            def __init__(self, _opts: dict[str, Any]) -> None:
                pass

            def __enter__(self) -> OversizedYDL:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
                return {"id": "dQw4w9WgXcQ", "filesize": 60 * 1024 * 1024, "is_live": False}

        class LiveYDL(OversizedYDL):
            def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
                return {"id": "dQw4w9WgXcQ", "is_live": True}

        provider = YtDlpAudioProvider()
        with patch("app.modules.youtube.infrastructure.ytdlp_provider.yt_dlp.YoutubeDL", OversizedYDL):
            with self.assertRaises(FileTooLargeError):
                await provider.download_audio("dQw4w9WgXcQ")

        with patch("app.modules.youtube.infrastructure.ytdlp_provider.yt_dlp.YoutubeDL", LiveYDL):
            with self.assertRaises(VideoUnavailableError):
                await provider.download_audio("dQw4w9WgXcQ")

    async def test_provider_single_pass_native_m4a_and_cleanup(self) -> None:
        captured_opts = []

        class DownloadYDL:
            def __init__(self, opts: dict[str, Any]) -> None:
                self._opts = opts
                captured_opts.append(opts)

            def __enter__(self) -> DownloadYDL:
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
                if download:
                    raise AssertionError("Must probe once and reuse process_ie_result")
                return {
                    "id": "dQw4w9WgXcQ",
                    "title": "أنت عمري",
                    "artist": "أم كلثوم",
                    "duration": 625,
                    "format_id": "140",
                    "protocol": "https",
                    "is_live": False,
                }

            def process_ie_result(self, info: dict[str, Any], download: bool = True) -> dict[str, Any]:
                if download:
                    outtmpl = str(self._opts["outtmpl"])
                    m4a_path = Path(outtmpl.replace("%(ext)s", "m4a"))
                    m4a_path.write_bytes(b"ftypM4A-fake-audio")
                return info

        provider = YtDlpAudioProvider()
        with patch("app.modules.youtube.infrastructure.ytdlp_provider.yt_dlp.YoutubeDL", DownloadYDL):
            asset = await provider.download_audio("dQw4w9WgXcQ")

        try:
            self.assertTrue(asset.file_path.is_file())
            self.assertEqual(asset.file_path.suffix, ".m4a")
            self.assertIsNotNone(asset.metrics)
            assert asset.metrics is not None
            self.assertEqual(asset.metrics.format_id, "140")
            self.assertEqual(asset.metrics.protocol, "https")
            [opts] = captured_opts
            self.assertEqual(opts["extractor_args"]["youtube"]["player_client"], ["android", "ios"])
            self.assertEqual(opts["concurrent_fragment_downloads"], 4)
            self.assertEqual(opts["socket_timeout"], 15)
            self.assertTrue(opts["noplaylist"])
        finally:
            provider.cleanup(asset.temp_dir)

        self.assertFalse(asset.temp_dir.exists())

    async def test_download_tries_public_player_before_configured_cookies(self) -> None:
        from app.modules.youtube.infrastructure import ytdlp_provider

        with tempfile.TemporaryDirectory() as tmp:
            cookies = Path(tmp) / "cookies.txt"
            cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            provider = YtDlpAudioProvider(cookie_resolver=CookieResolver(str(cookies)))
            mobile, anonymous, authenticated = MagicMock(), MagicMock(), MagicMock()
            mobile.__enter__.return_value = mobile
            mobile.extract_info.return_value = {"id": "Vj35pfKvF08"}
            mobile.process_ie_result.side_effect = DownloadError("HTTP Error 403: Forbidden")
            anonymous.__enter__.return_value = anonymous
            authenticated.__enter__.return_value = authenticated
            anonymous.extract_info.side_effect = DownloadError("Sign in to confirm you're not a bot")
            authenticated.extract_info.return_value = {"is_live": True}

            with patch.object(
                ytdlp_provider.yt_dlp, "YoutubeDL", side_effect=[mobile, anonymous, authenticated]
            ) as factory, self.assertRaises(VideoUnavailableError):
                await provider.download_audio("Vj35pfKvF08")

            self.assertNotIn("cookiefile", factory.call_args_list[0].args[0])
            self.assertNotIn("cookiefile", factory.call_args_list[1].args[0])
            self.assertIn("cookiefile", factory.call_args_list[2].args[0])
            self.assertEqual(factory.call_args_list[2].args[0]["extractor_args"]["youtube"]["player_client"], ["web"])

    async def test_mobile_unavailable_error_tries_default_player(self) -> None:
        mobile = MagicMock()
        mobile.__enter__.return_value = mobile
        mobile.extract_info.side_effect = DownloadError("ERROR: [youtube] This video is unavailable")
        default = MagicMock()
        default.__enter__.return_value = default
        default.extract_info.return_value = {"is_live": True}
        provider = YtDlpAudioProvider(cookie_resolver=MagicMock(stage_writable_copy=MagicMock(return_value=None)))

        with patch("app.modules.youtube.infrastructure.ytdlp_provider.yt_dlp.YoutubeDL",
                   side_effect=[mobile, default]) as factory, self.assertRaises(VideoUnavailableError):
            await provider.download_audio("Vj35pfKvF08")

        self.assertEqual(factory.call_count, 2)

    async def test_all_clients_blocked_reports_the_youtube_block_error(self) -> None:
        resolver = MagicMock(stage_writable_copy=MagicMock(return_value=Path("cookies.txt")))
        provider = YtDlpAudioProvider(cookie_resolver=resolver)
        def fake_client(_opts):
            ydl = MagicMock()
            ydl.__enter__.return_value = ydl
            ydl.extract_info.side_effect = DownloadError("Sign in to confirm you're not a bot")
            return ydl

        with patch("app.modules.youtube.infrastructure.ytdlp_provider.yt_dlp.YoutubeDL",
                   side_effect=fake_client), self.assertRaises(BotBlockedError):
            await provider.download_audio("Vj35pfKvF08")


class TestJamendoProvider(unittest.IsolatedAsyncioTestCase):
    async def test_download_checks_bytes_when_cdn_labels_mp3_as_html(self) -> None:
        async def remaining():
            yield b"audio"

        response = MagicMock(status=200, content_type="text/html", content_length=15)
        response.content.readexactly = AsyncMock(return_value=b"ID3\x04\x00\x00\x00\x00\x00\x00")
        response.content.iter_chunked.side_effect = lambda _size: remaining()
        url = "https://prod-1.storage.jamendo.com/download/track/123/mp31/"
        with tempfile.TemporaryDirectory() as directory, patch(
            "app.modules.youtube.infrastructure.jamendo_provider.aiohttp.ClientSession"
        ) as factory:
            session = factory.return_value.__aenter__.return_value
            session.get = MagicMock()
            session.get.return_value.__aenter__.return_value = response
            path = Path(directory) / "audio.mp3"
            await JamendoAudioProvider._save_mp3(url, path)
            self.assertEqual(path.read_bytes(), response.content.readexactly.return_value + b"audio")

            response.content.readexactly.return_value = b"<html>oops"
            with self.assertRaises(DownloadFailedError):
                await JamendoAudioProvider._save_mp3(url, path)

    async def test_search_requires_permission_license_and_matching_title(self) -> None:
        provider = JamendoAudioProvider()
        row = {
            "id": "123",
            "name": "صوت العود",
            "artist_name": "فنان",
            "duration": 200,
            "audiodownload_allowed": True,
            "audiodownload": "https://prod-1.storage.jamendo.com/download/track/123/mp31/",
            "license_ccurl": "https://creativecommons.org/licenses/by/4.0/",
        }
        with patch.object(provider, "_tracks", AsyncMock(return_value=[
            {**row, "id": "10", "audiodownload_allowed": False},
            {**row, "id": "11", "audiodownload": "https://storage.jamendo.com.example.org/audio.mp3"},
            {**row, "id": "12", "license_ccurl": "https://example.org/"},
            {**row, "id": "13", "name": "Unrelated"},
            row,
        ])):
            tracks = await provider.search("صوت العود")

        self.assertEqual([track.video_id for track in tracks], ["jm_123"])
        self.assertEqual(tracks[0].source, "jamendo")

    async def test_arabic_instrument_alias_keeps_only_matching_downloads(self) -> None:
        provider = JamendoAudioProvider()
        row = {
            "id": "123", "name": "Arabic Oud", "artist_name": "TimTaj",
            "audiodownload_allowed": True,
            "audiodownload": "https://prod-1.storage.jamendo.com/download/track/123/mp31/",
            "license_ccurl": "https://creativecommons.org/licenses/by/4.0/",
        }
        with patch.object(provider, "_tracks", AsyncMock(side_effect=[[], [row, row]])) as tracks:
            self.assertEqual([track.title for track in await provider.search("عود")], ["Arabic Oud"])
        self.assertEqual([call.kwargs["search"] for call in tracks.await_args_list], ["عود", "Oud"])

    async def test_missing_jamendo_client_id_reports_a_search_failure(self) -> None:
        with self.assertRaisesRegex(DownloadFailedError, "client ID is not configured"):
            await JamendoAudioProvider().search("Arabic Trap")

    async def test_download_checks_current_permission_before_fetching_audio(self) -> None:
        provider = JamendoAudioProvider()
        with patch.object(provider, "_tracks", AsyncMock(return_value=[{
            "id": "123", "audiodownload_allowed": False,
        }])), patch.object(provider, "_save_mp3", AsyncMock()) as save:
            with self.assertRaises(VideoUnavailableError):
                await provider.download_audio("jm_123")
        save.assert_not_awaited()


class TestPresentationHandlers(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.mock_provider = MagicMock()
        self.mock_provider.search = AsyncMock()
        self.archive_provider = MagicMock(search=AsyncMock())
        self.jamendo_provider = MagicMock(search=AsyncMock())
        self.mock_provider.download_audio = AsyncMock()
        self.mock_provider.cleanup = MagicMock(side_effect=YtDlpAudioProvider().cleanup)
        self.cache = InMemoryFileIdCache(max_entries=10)
        self.handlers = YouTubeHandlers(
            search_use_case=SearchTracksUseCase(self.mock_provider),
            fetch_use_case=FetchAudioUseCase(self.mock_provider, self.cache),
            archive_search_use_case=SearchTracksUseCase(self.archive_provider),
            jamendo_search_use_case=SearchTracksUseCase(self.jamendo_provider),
        )

    async def test_bare_trigger_replies_prompt(self) -> None:
        msg = MagicMock(spec=Message)
        msg.text = "يوت"
        msg.reply = AsyncMock()

        await self.handlers.handle_bare_trigger(msg)
        msg.reply.assert_awaited_once_with("يوت شو !")

    async def test_search_handler_displays_inline_keyboard(self) -> None:
        status_msg = MagicMock(spec=Message)
        status_msg.edit_text = AsyncMock()

        msg = MagicMock(spec=Message)
        msg.text = "يوت انت عمري"
        msg.from_user = MagicMock(spec=User, id=42)
        msg.reply = AsyncMock(return_value=status_msg)

        self.mock_provider.search.return_value = [
            YouTubeTrack(video_id="dQw4w9WgXcQ", title="أم كلثوم - أنت عمري", duration_seconds=625)
        ]

        await self.handlers.handle_search(msg)
        self.archive_provider.search.assert_not_awaited()
        self.jamendo_provider.search.assert_not_awaited()
        self.assertIn("نتائج يوتيوب", status_msg.edit_text.await_args.args[0])
        msg.reply.assert_awaited_once_with("جاري البحث... 🔍")
        status_msg.edit_text.assert_awaited_once()
        self.assertIsNotNone(status_msg.edit_text.await_args.kwargs["reply_markup"])

    async def test_archive_command_searches_only_archive(self) -> None:
        status = MagicMock(spec=Message, edit_text=AsyncMock())
        message = MagicMock(spec=Message, text="بحث أنت عمري", reply=AsyncMock(return_value=status))
        message.from_user = MagicMock(spec=User, id=42)
        self.archive_provider.search.return_value = [
            YouTubeTrack("ar_0123456789abcdef", "أنت عمري", 3630, source="archive")
        ]

        await self.handlers.handle_archive_search(message)

        self.archive_provider.search.assert_awaited_once_with("أنت عمري", limit=3)
        self.mock_provider.search.assert_not_awaited()
        self.jamendo_provider.search.assert_not_awaited()
        self.assertIn("نتائج الأرشيف", status.edit_text.await_args.args[0])

    async def test_jamendo_command_searches_only_jamendo(self) -> None:
        status = MagicMock(spec=Message, edit_text=AsyncMock())
        message = MagicMock(spec=Message, text="جيم Arabic Trap", reply=AsyncMock(return_value=status))
        message.from_user = MagicMock(spec=User, id=42)
        self.jamendo_provider.search.return_value = [
            YouTubeTrack("jm_2241214", "Arabic Trap", 90, source="jamendo")
        ]

        await self.handlers.handle_jamendo_search(message)

        self.jamendo_provider.search.assert_awaited_once_with("Arabic Trap", limit=3)
        self.mock_provider.search.assert_not_awaited()
        self.archive_provider.search.assert_not_awaited()
        self.assertIn("نتائج Jamendo", status.edit_text.await_args.args[0])

    async def test_direct_link_reuses_a_cached_file_without_search(self) -> None:
        await self.cache.set("Vj35pfKvF08", "CACHED_ID", "Recording")
        status_msg = MagicMock(spec=Message, answer_audio=AsyncMock(), delete=AsyncMock())
        msg = MagicMock(
            spec=Message,
            text="يوت https://youtu.be/Vj35pfKvF08",
            reply=AsyncMock(return_value=status_msg),
        )

        await self.handlers.handle_search(msg)

        self.mock_provider.search.assert_not_awaited()
        self.mock_provider.download_audio.assert_not_awaited()
        status_msg.answer_audio.assert_awaited_once_with(audio="CACHED_ID")

    async def test_archive_attribution_is_kept_on_cached_delivery(self) -> None:
        track_id = "ar_0123456789abcdef"
        caption = "CompMusic — CC BY-NC 4.0\nhttps://zenodo.org/records/1291776"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audio.mp3"
            self.mock_provider.download_audio.return_value = AudioAsset(
                path, Path(tmp), "Recording", "Orchestra", 120, caption=caption
            )
            sent_msg = MagicMock(spec=Message, audio=MagicMock(file_id="ARCHIVE_ID"))
            status_msg = MagicMock(
                spec=Message,
                answer_audio=AsyncMock(return_value=sent_msg),
                edit_text=AsyncMock(),
                delete=AsyncMock(),
            )
            callback = MagicMock(
                spec=CallbackQuery,
                data=f"yt_dl:{track_id}:42",
                from_user=MagicMock(spec=User, id=42),
                message=status_msg,
                answer=AsyncMock(),
            )

            await self.handlers.handle_download(callback)
            self.assertEqual(status_msg.answer_audio.await_args.kwargs["caption"], caption)
            status_msg.answer_audio.reset_mock()
            await self.handlers.handle_download(callback)

            self.mock_provider.download_audio.assert_awaited_once_with(track_id)
            status_msg.answer_audio.assert_awaited_once_with(
                audio="ARCHIVE_ID", caption=caption, parse_mode=None
            )

    async def test_archive_url_rejection_uploads_the_same_recording_from_disk(self) -> None:
        track_id = "ar_0123456789abcdef"
        remote = RemoteAudio("https://archive.org/download/example/audio.mp3", "Track", "Artist", 120, "Archive")
        fetch = FetchAudioUseCase(self.mock_provider, self.cache, remote_audio=lambda _: remote)
        handlers = YouTubeHandlers(SearchTracksUseCase(self.mock_provider), fetch)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "audio.mp3"
            self.mock_provider.download_audio.return_value = AudioAsset(
                path, Path(tmp), "Track", "Artist", 120, caption=remote.caption
            )
            sent_msg = MagicMock(spec=Message, audio=MagicMock(file_id="ARCHIVE_ID"))
            error = TelegramBadRequest(SendAudio(chat_id=1, audio=remote.url), "failed to get HTTP URL")
            status_msg = MagicMock(
                spec=Message,
                answer_audio=AsyncMock(side_effect=[error, sent_msg]),
                edit_text=AsyncMock(),
                delete=AsyncMock(),
            )
            callback = MagicMock(
                spec=CallbackQuery,
                data=f"yt_dl:{track_id}:42",
                from_user=MagicMock(spec=User, id=42),
                message=status_msg,
                answer=AsyncMock(),
            )

            await handlers.handle_download(callback)

            self.mock_provider.download_audio.assert_awaited_once_with(track_id)
            direct, upload = status_msg.answer_audio.await_args_list
            self.assertEqual(direct.kwargs["audio"], remote.url)
            self.assertIsInstance(upload.kwargs["audio"], FSInputFile)
            self.assertEqual(upload.kwargs["caption"], remote.caption)

    async def test_cancel_restricts_other_users_and_allows_requester(self) -> None:
        other_cb = MagicMock(spec=CallbackQuery)
        other_cb.data = "yt_cancel:42"
        other_cb.from_user = MagicMock(spec=User, id=99)
        other_cb.answer = AsyncMock()
        other_cb.message = MagicMock(spec=Message)
        other_cb.message.delete = AsyncMock()

        await self.handlers.handle_cancel(other_cb)
        self.assertTrue(other_cb.answer.await_args.kwargs.get("show_alert"))
        other_cb.message.delete.assert_not_awaited()

        owner_cb = MagicMock(spec=CallbackQuery)
        owner_cb.data = "yt_cancel:42"
        owner_cb.from_user = MagicMock(spec=User, id=42)
        owner_cb.answer = AsyncMock()
        owner_cb.message = MagicMock(spec=Message)
        owner_cb.message.delete = AsyncMock()

        await self.handlers.handle_cancel(owner_cb)
        owner_cb.message.delete.assert_awaited_once()

    async def test_download_sends_audio_caches_file_id_and_cleans_temp(self) -> None:
        temp_dir = Path(tempfile.mkdtemp(prefix="sahbna_yt_test_"))
        m4a_file = temp_dir / "dQw4w9WgXcQ.m4a"
        m4a_file.write_bytes(b"ftypM4Atest")

        self.mock_provider.download_audio.return_value = AudioAsset(
            file_path=m4a_file,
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

        with self.assertLogs("app.modules.youtube.presentation.handlers", level="INFO") as logs:
            await self.handlers.handle_download(cb)

        self.assertEqual(status_msg.edit_text.await_count, 2)
        status_msg.answer_audio.assert_awaited_once()
        status_msg.delete.assert_awaited_once()
        self.mock_provider.cleanup.assert_called_once_with(temp_dir)
        self.assertFalse(temp_dir.exists())
        self.assertEqual(await self.cache.get("dQw4w9WgXcQ"), "CACHED_FILE_ID_123")
        record = logs.records[-1]
        self.assertEqual(record.getMessage(), "Telegram audio delivered")
        self.assertGreaterEqual(record.download_sec, 0)
        self.assertGreaterEqual(record.upload_sec, 0)
        self.assertIsNotNone(record.file_size_mb)

        # Second click hits Telegram file_id cache immediately without calling provider.
        self.mock_provider.download_audio.reset_mock()
        status_msg.answer_audio.reset_mock()
        await self.handlers.handle_download(cb)
        self.mock_provider.download_audio.assert_not_awaited()
        status_msg.answer_audio.assert_awaited_once_with(audio="CACHED_FILE_ID_123")

    async def test_bot_blocked_error_shows_clear_arabic_notice(self) -> None:
        self.mock_provider.download_audio.side_effect = BotBlockedError("blocked")

        status_msg = MagicMock(spec=Message)
        status_msg.bot = None
        status_msg.edit_text = AsyncMock()

        cb = MagicMock(spec=CallbackQuery)
        cb.data = "yt_dl:dQw4w9WgXcQ:42"
        cb.from_user = MagicMock(spec=User, id=42)
        cb.message = status_msg
        cb.answer = AsyncMock()

        await self.handlers.handle_download(cb)
        last_text = status_msg.edit_text.await_args.args[0]
        self.assertIn("cookies.txt", last_text)

    async def test_voice_fallback_is_sent_with_its_cached_media_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_dir = Path(tmp)
            self.mock_provider.download_audio.return_value = AudioAsset(
                temp_dir / "audio.ogg", temp_dir, "أنت عمري", "أم كلثوم", 3499
            )
            status_msg = MagicMock(spec=Message)
            sent_msg = MagicMock(spec=Message, audio=None, voice=MagicMock(file_id="VOICE_ID"))
            status_msg.answer_voice = AsyncMock(return_value=sent_msg)
            status_msg.edit_text = AsyncMock()
            status_msg.delete = AsyncMock()
            cb = MagicMock(spec=CallbackQuery, data="yt_dl:dQw4w9WgXcQ:42")
            cb.from_user = MagicMock(spec=User, id=42)
            cb.message = status_msg
            cb.answer = AsyncMock()

            await self.handlers.handle_download(cb)
            self.assertEqual(status_msg.answer_voice.await_args.kwargs["duration"], 3499)

            self.mock_provider.download_audio.reset_mock()
            status_msg.answer_voice.reset_mock()
            await self.handlers.handle_download(cb)
            self.mock_provider.download_audio.assert_not_awaited()
            status_msg.answer_voice.assert_awaited_once_with(voice="VOICE_ID")


if __name__ == "__main__":
    unittest.main()
