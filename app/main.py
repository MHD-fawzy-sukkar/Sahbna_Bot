"""Application entry point wiring Bot, Dispatcher, middlewares, modules, and health server."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys
import time
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeDefault,
)
from pydantic import ValidationError

from app.core.config import Settings, load_settings
from app.core.health import HealthServer
from app.core.loader import collect_module_commands, discover_and_register_modules
from app.core.logger import setup_logging
from app.middlewares.error_handler import ErrorHandlerMiddleware

logger = logging.getLogger(__name__)


def create_bot(settings: Settings) -> Bot:
    """Instantiate the aiogram Bot with safe default properties."""
    return Bot(
        token=settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def create_dispatcher(settings: Settings, started_at: float) -> Dispatcher:
    """Create and configure the Dispatcher with global middleware and feature modules."""
    dp = Dispatcher(
        settings=settings,
        started_at=started_at,
    )

    # Global error boundary wrapping every update across all registered modules.
    dp.update.outer_middleware(ErrorHandlerMiddleware())

    # Auto-discover and register all isolated feature modules under app/modules/.
    loaded = discover_and_register_modules(dp)
    logger.info("Module registration complete", extra={"modules": loaded, "count": len(loaded)})

    return dp


async def _stop_polling_safely(dp: Dispatcher) -> None:
    """Stop aiogram polling if it is currently active."""
    with contextlib.suppress(RuntimeError):
        await dp.stop_polling()


def _install_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    stop_event: asyncio.Event,
    dp: Dispatcher,
) -> None:
    """Register SIGINT and SIGTERM handlers for graceful shutdown."""

    def _trigger_shutdown(sig_name: str) -> None:
        if stop_event.is_set():
            return
        logger.info("Shutdown signal received", extra={"signal": sig_name})
        stop_event.set()
        loop.create_task(_stop_polling_safely(dp))

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _trigger_shutdown, sig.name)
        except NotImplementedError:
            # Windows event loops do not implement add_signal_handler; fall back to signal.signal.
            def _win_handler(_signum: int, _frame: Any, _name: str = sig.name) -> None:
                loop.call_soon_threadsafe(_trigger_shutdown, _name)

            signal.signal(sig, _win_handler)


async def _register_bot_commands(bot: Bot, commands: list[BotCommand]) -> None:
    """Publish slash commands to Telegram so the '/' autocomplete menu appears everywhere."""
    if not commands:
        return
    scopes = (
        BotCommandScopeDefault(),
        BotCommandScopeAllPrivateChats(),
        BotCommandScopeAllGroupChats(),
    )
    for scope in scopes:
        try:
            await bot.set_my_commands(commands=commands, scope=scope)
        except Exception:
            logger.warning(
                "Failed to register bot commands for scope",
                extra={"scope": type(scope).__name__},
                exc_info=True,
            )
    logger.info(
        "Registered Telegram slash command menu",
        extra={"commands": [c.command for c in commands]},
    )


async def _run_polling(dp: Dispatcher, bot: Bot, stop_event: asyncio.Event) -> None:
    """Run aiogram polling and signal the sibling health server to stop on exit."""
    try:
        commands = collect_module_commands()
        await _register_bot_commands(bot, commands)
        logger.info("Starting Telegram bot polling")
        await dp.start_polling(
            bot,
            handle_signals=False,
            close_bot_session=False,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        stop_event.set()
        logger.info("Telegram bot polling stopped")


async def run_app(settings: Settings) -> None:
    """Run the Telegram bot polling loop and HTTP health server concurrently."""
    started_at = time.monotonic()
    bot = create_bot(settings)
    dp = create_dispatcher(settings, started_at=started_at)
    health_server = HealthServer(
        port=settings.port,
        env=settings.env,
        started_at=started_at,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    _install_signal_handlers(loop, stop_event, dp)

    logger.info(
        "Application starting",
        extra={"env": settings.env, "port": settings.port},
    )

    try:
        await asyncio.gather(
            _run_polling(dp, bot, stop_event),
            health_server.serve(stop_event),
        )
    finally:
        await bot.session.close()
        logger.info("Application shutdown complete")


def main() -> None:
    """CLI entry point: validate config fast, initialize logging, and start the event loop."""
    try:
        settings = load_settings()
    except ValidationError as exc:
        print(f"Configuration error — cannot start bot:\n{exc}", file=sys.stderr)
        sys.exit(1)

    setup_logging(level=settings.log_level, json_logs=settings.is_production)

    try:
        asyncio.run(run_app(settings))
    except KeyboardInterrupt:
        logger.info("Interrupted by user")


if __name__ == "__main__":
    main()
