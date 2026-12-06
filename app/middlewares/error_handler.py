"""Global error boundary middleware that isolates module failures and prevents crashes."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update

logger = logging.getLogger(__name__)

_DEFAULT_USER_ERROR_TEXT = "Something went wrong while processing your request. Please try again."


class ErrorHandlerMiddleware(BaseMiddleware):
    """Outer update middleware catching unhandled exceptions from any module or middleware."""

    def __init__(self, notify_user: bool = True) -> None:
        self._notify_user = notify_user

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        try:
            return await handler(event, data)
        except asyncio.CancelledError:
            # Always propagate task cancellation so graceful shutdown completes cleanly.
            raise
        except Exception as exc:
            context = self._extract_context(event, data)
            context["error_type"] = type(exc).__name__
            logger.exception("Unhandled exception during update processing", extra=context)

            if self._notify_user:
                await self._safe_notify_user(event)

            return None

    @staticmethod
    def _extract_context(event: TelegramObject, data: dict[str, Any]) -> dict[str, Any]:
        context: dict[str, Any] = {"event_class": type(event).__name__}

        if isinstance(event, Update):
            context["update_id"] = event.update_id
            context["event_type"] = event.event_type
            inner = event.event
        else:
            inner = event

        user = data.get("event_from_user") or getattr(inner, "from_user", None)
        chat = data.get("event_chat") or getattr(inner, "chat", None)
        if chat is None and isinstance(inner, CallbackQuery) and inner.message is not None:
            chat = inner.message.chat

        if user is not None:
            context["user_id"] = getattr(user, "id", None)
        if chat is not None:
            context["chat_id"] = getattr(chat, "id", None)

        return context

    @staticmethod
    async def _safe_notify_user(event: TelegramObject) -> None:
        """Best-effort generic error response without leaking internal details."""
        target = event.event if isinstance(event, Update) else event
        try:
            if isinstance(target, Message):
                await target.answer(_DEFAULT_USER_ERROR_TEXT)
            elif isinstance(target, CallbackQuery):
                await target.answer(_DEFAULT_USER_ERROR_TEXT, show_alert=True)
        except Exception:
            logger.debug("Failed to deliver fallback error notice to user", exc_info=True)
