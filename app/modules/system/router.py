"""System module command handlers for deployment verification and status checks."""

from __future__ import annotations

import html
import time

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import BotCommand, Message

from app.core.config import Settings

router = Router(name="system")
_MODULE_LOADED_AT = time.monotonic()

COMMANDS: list[BotCommand] = [
    BotCommand(command="start", description="بدء استخدام البوت"),
    BotCommand(command="ping", description="فحص حالة البوت ومدة التشغيل"),
    BotCommand(command="help", description="عرض الأوامر وطريقة الاستخدام"),
]


def format_uptime(seconds: float) -> str:
    """Format elapsed seconds into a compact human-readable duration."""
    total_seconds = max(0, int(seconds))
    days, rem = divmod(total_seconds, 86_400)
    hours, rem = divmod(rem, 3_600)
    minutes, secs = divmod(rem, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or parts:
        parts.append(f"{hours}h")
    if minutes or parts:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


@router.message(CommandStart())
async def handle_start(message: Message) -> None:
    """Greet the user and confirm the bot is online."""
    raw_name = message.from_user.first_name if message.from_user else "there"
    safe_name = html.escape(raw_name)
    await message.answer(
        f"Hello, <b>{safe_name}</b>!\n\n"
        "The bot is online and ready.\n"
        "Use /ping to check current status and uptime."
    )


@router.message(Command("ping"))
async def handle_ping(
    message: Message,
    started_at: float = _MODULE_LOADED_AT,
    settings: Settings | None = None,
) -> None:
    """Report bot health status, environment, and process uptime."""
    uptime_seconds = max(0.0, time.monotonic() - started_at)
    env_label = settings.env if settings is not None else "unknown"

    await message.answer(
        "<b>Pong!</b>\n"
        f"• <b>Status:</b> Operational\n"
        f"• <b>Uptime:</b> <code>{format_uptime(uptime_seconds)}</code>\n"
        f"• <b>Environment:</b> <code>{html.escape(env_label)}</code>"
    )


@router.message(Command("help"))
async def handle_help(message: Message) -> None:
    """Display available bot commands and usage hints."""
    await message.answer(
        "<b>الأوامر المتاحة:</b>\n"
        "• /start — بدء استخدام البوت\n"
        "• /ping — فحص حالة البوت ومدة التشغيل\n"
        "• /help — عرض هذه القائمة\n\n"
        "<b>الميزات:</b>\n"
        "• اكتب <code>يوت اسم الأغنية</code> أو <code>يوت رابط الفيديو</code> ليوتيوب 🎵\n"
        "• اكتب <code>بحث اسم الأغنية</code> للبحث في Internet Archive 🎵\n"
        "• اكتب <code>جيم اسم الأغنية</code> للبحث في Jamendo 🎵"
    )
