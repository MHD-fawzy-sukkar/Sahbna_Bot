"""Automated verification tests for the Telegram bot foundation."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command
from aiogram.types import Chat, Message, Update, User
from pydantic import ValidationError

from app.core.config import Settings
from app.core.health import HealthServer
from app.core.loader import discover_and_register_modules
from app.core.logger import JsonFormatter, setup_logging
from app.main import create_dispatcher
from app.middlewares.error_handler import ErrorHandlerMiddleware
from app.modules.system.router import format_uptime, handle_ping, handle_start, router as system_router
from app.modules.youtube.router import router as youtube_router


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestConfig(unittest.TestCase):
    def test_missing_bot_token_fails_fast(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None)  # type: ignore[call-arg]

    def test_blank_bot_token_fails_fast(self) -> None:
        with patch.dict(os.environ, {"BOT_TOKEN": "   "}, clear=True):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None)  # type: ignore[call-arg]

    def test_valid_settings_and_defaults(self) -> None:
        with patch.dict(
            os.environ,
            {"BOT_TOKEN": "123456:ABC-DEF", "ENV": "PRODUCTION", "LOG_LEVEL": "debug"},
            clear=True,
        ):
            settings = Settings(_env_file=None)  # type: ignore[call-arg]
            self.assertEqual(settings.bot_token.get_secret_value(), "123456:ABC-DEF")
            self.assertNotIn("123456:ABC-DEF", repr(settings.bot_token))
            self.assertEqual(settings.port, 7860)
            self.assertEqual(settings.env, "production")
            self.assertEqual(settings.log_level, "DEBUG")
            self.assertTrue(settings.is_production)

    def test_main_exits_nonzero_without_bot_token(self) -> None:
        project_root = str(Path(__file__).resolve().parent.parent)
        clean_env = {k: v for k, v in os.environ.items() if k.upper() != "BOT_TOKEN"}
        clean_env["PYTHONPATH"] = project_root
        with tempfile.TemporaryDirectory() as empty_cwd:
            result = subprocess.run(
                [sys.executable, "-m", "app.main"],
                cwd=empty_cwd,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        self.assertEqual(result.returncode, 1)
        self.assertIn("BOT_TOKEN", result.stderr.upper())


class TestLogger(unittest.TestCase):
    def test_json_formatter_outputs_structured_json(self) -> None:
        formatter = JsonFormatter()
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello %s",
            args=("world",),
            exc_info=None,
        )
        record.feature = "system"
        rendered = formatter.format(record)
        parsed = json.loads(rendered)
        self.assertEqual(parsed["level"], "INFO")
        self.assertEqual(parsed["logger"], "app.test")
        self.assertEqual(parsed["message"], "hello world")
        self.assertEqual(parsed["context"]["feature"], "system")
        self.assertIn("timestamp", parsed)

    def test_setup_logging_initializes_root_handler(self) -> None:
        setup_logging(level="INFO", json_logs=True)
        root = logging.getLogger()
        self.assertEqual(len(root.handlers), 1)
        self.assertIsInstance(root.handlers[0].formatter, JsonFormatter)


class TestHealthServer(unittest.IsolatedAsyncioTestCase):
    async def test_health_endpoint_returns_200_json_and_shuts_down(self) -> None:
        port = _get_free_port()
        stop_event = asyncio.Event()
        server = HealthServer(
            port=port,
            env="production",
            started_at=time.monotonic() - 10.0,
            host="127.0.0.1",
        )

        serve_task = asyncio.create_task(server.serve(stop_event))
        try:
            # Give the server a brief moment to bind the listening socket.
            await asyncio.sleep(0.15)
            async with aiohttp.ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{port}/health") as resp:
                    self.assertEqual(resp.status, 200)
                    body = await resp.json()
                    self.assertEqual(body["status"], "ok")
                    self.assertEqual(body["env"], "production")
                    self.assertGreaterEqual(body["uptime_seconds"], 10.0)
                    self.assertIn("timestamp", body)
        finally:
            stop_event.set()
            await asyncio.wait_for(serve_task, timeout=5.0)


class TestErrorHandlerMiddleware(unittest.IsolatedAsyncioTestCase):
    async def test_catches_unhandled_exception_and_notifies_user(self) -> None:
        middleware = ErrorHandlerMiddleware(notify_user=True)

        fake_message = MagicMock(spec=Message)
        fake_message.from_user = MagicMock(spec=User, id=42)
        fake_message.chat = MagicMock(spec=Chat, id=99)
        fake_message.answer = AsyncMock()

        async def crashing_handler(_event: object, _data: dict[str, object]) -> None:
            raise RuntimeError("simulated plugin crash")

        with self.assertLogs("app.middlewares.error_handler", level="ERROR") as logs:
            result = await middleware(crashing_handler, fake_message, {})

        self.assertIsNone(result)
        fake_message.answer.assert_awaited_once()
        self.assertTrue(any("Unhandled exception" in msg for msg in logs.output))

    async def test_propagates_cancelled_error(self) -> None:
        middleware = ErrorHandlerMiddleware(notify_user=False)
        fake_update = MagicMock(spec=Update)

        async def cancelled_handler(_event: object, _data: dict[str, object]) -> None:
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await middleware(cancelled_handler, fake_update, {})


class TestSystemModuleAndLoader(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # Detach module-level routers between isolated Dispatcher tests.
        system_router._parent_router = None
        youtube_router._parent_router = None

    def tearDown(self) -> None:
        system_router._parent_router = None
        youtube_router._parent_router = None

    def test_module_auto_discovery_registers_system(self) -> None:
        dp = Dispatcher()
        loaded = discover_and_register_modules(dp)
        self.assertIn("system", loaded)
        self.assertIn("youtube", loaded)

    def test_create_dispatcher_wires_middleware_and_modules(self) -> None:
        settings = Settings(_env_file=None, bot_token="123456:ABC-DEF")  # type: ignore[call-arg]
        dp = create_dispatcher(settings=settings, started_at=time.monotonic())
        router_names = {r.name for r in dp.sub_routers}
        self.assertIn("system", router_names)
        self.assertIn("youtube", router_names)
        used_updates = set(dp.resolve_used_update_types())
        self.assertIn("message", used_updates)
        self.assertIn("callback_query", used_updates)

    async def test_dispatcher_error_boundary_end_to_end(self) -> None:
        settings = Settings(_env_file=None, bot_token="123456:ABC-DEF")  # type: ignore[call-arg]
        dp = create_dispatcher(settings=settings, started_at=time.monotonic())

        faulty_router = Router(name="faulty")

        @faulty_router.message(Command("boom"))
        async def handle_boom(_message: Message) -> None:
            raise ValueError("boom from isolated feature module")

        dp.include_router(faulty_router)

        bot = MagicMock(spec=Bot)
        bot.id = 123456
        bot.__call__ = AsyncMock(return_value=True)

        update = Update(
            update_id=1,
            message=Message(
                message_id=10,
                date=int(time.time()),
                chat=Chat(id=555, type="private"),
                from_user=User(id=777, is_bot=False, first_name="Tester"),
                text="/boom",
            ),
        )

        with self.assertLogs("app.middlewares.error_handler", level="ERROR") as logs:
            await dp.feed_update(bot=bot, update=update)

        self.assertTrue(any("boom from isolated feature module" in line for line in logs.output))

    def test_format_uptime(self) -> None:
        self.assertEqual(format_uptime(5), "5s")
        self.assertEqual(format_uptime(125), "2m 5s")
        self.assertEqual(format_uptime(90061), "1d 1h 1m 1s")

    async def test_start_and_ping_handlers(self) -> None:
        settings = Settings(_env_file=None, bot_token="123456:ABC-DEF", env="staging")  # type: ignore[call-arg]

        msg = MagicMock(spec=Message)
        msg.from_user = MagicMock(spec=User, first_name="<b>Alice</b>")
        msg.answer = AsyncMock()

        await handle_start(msg)
        start_text = msg.answer.await_args.args[0]
        self.assertIn("&lt;b&gt;Alice&lt;/b&gt;", start_text)
        self.assertIn("/ping", start_text)

        msg.answer.reset_mock()
        await handle_ping(msg, started_at=time.monotonic() - 65, settings=settings)
        ping_text = msg.answer.await_args.args[0]
        self.assertIn("Pong!", ping_text)
        self.assertIn("Operational", ping_text)
        self.assertIn("staging", ping_text)
        self.assertIn("1m", ping_text)


if __name__ == "__main__":
    unittest.main()
