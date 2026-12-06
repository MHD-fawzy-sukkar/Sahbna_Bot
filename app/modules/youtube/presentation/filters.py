"""Telegram message trigger filters for the Arabic YouTube command."""

from __future__ import annotations

_TRIGGER_WORD = "يوت"
_TRIGGER_PREFIX = "يوت "


def is_bare_youtube_trigger(text: str | None) -> bool:
    """Return True when the message contains only the bare word 'يوت'."""
    if not text:
        return False
    return text.strip().casefold() == _TRIGGER_WORD


def extract_youtube_query(text: str | None) -> str | None:
    """Extract the trimmed search query when text starts with 'يوت '."""
    if not text:
        return None
    trimmed = text.strip()
    if not trimmed.casefold().startswith(_TRIGGER_PREFIX):
        return None
    query = trimmed[len(_TRIGGER_PREFIX) :].strip()
    return query or None
