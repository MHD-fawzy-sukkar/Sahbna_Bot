"""Telegram message trigger filters for the Arabic YouTube command."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from app.modules.youtube.domain.entities import is_valid_video_id

_TRIGGER_WORD = "يوت"
_TRIGGER_PREFIX = "يوت "
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}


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
    return query.removeprefix("يوتيوب ").strip() or None


def extract_archive_query(text: str | None) -> str | None:
    """Extract the title or artist from 'بحث <query>'."""
    command, _, query = (text or "").strip().partition(" ")
    return (query.strip() or None) if command == "بحث" else None


def extract_jamendo_query(text: str | None) -> str | None:
    command, _, query = (text or "").strip().partition(" ")
    return (query.strip() or None) if command == "جيم" else None


def extract_youtube_video_id(query: str) -> str | None:
    """Recognize a single YouTube video URL inside an explicit download command."""
    try:
        url = urlsplit(query if "://" in query else f"https://{query}")
    except ValueError:
        return None
    if url.scheme not in {"https", "http"} or any(char.isspace() for char in query):
        return None
    path = url.path.strip("/").split("/")
    if url.netloc.lower() == "youtu.be" and len(path) == 1:
        video_id = path[0]
    elif url.netloc.lower() in _YOUTUBE_HOSTS:
        if path == ["watch"]:
            video_id = parse_qs(url.query).get("v", [""])[0]
        elif len(path) == 2 and path[0] in {"shorts", "live", "embed"}:
            video_id = path[1]
        else:
            return None
    else:
        return None
    return video_id if is_valid_video_id(video_id) else None
