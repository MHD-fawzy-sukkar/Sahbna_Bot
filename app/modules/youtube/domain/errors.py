"""Domain exceptions for YouTube audio operations."""

from __future__ import annotations


class YouTubeError(Exception):
    """Base domain error for the YouTube Audio module."""


class FileTooLargeError(YouTubeError):
    """Raised when even the smallest available audio stream exceeds Telegram's 50 MB limit."""


class VideoUnavailableError(YouTubeError):
    """Raised when a video is live, private, unavailable, or has an invalid ID."""


class BotBlockedError(YouTubeError):
    """Raised when YouTube requests verification during download."""

    def __init__(self, message: str, *, has_auth_cookies: bool = False) -> None:
        super().__init__(message)
        self.has_auth_cookies = has_auth_cookies


class DownloadFailedError(YouTubeError):
    """Raised when extraction, download, or fallback audio conversion fails."""


class ArchiveSearchError(YouTubeError):
    """Raised when Internet Archive search is unavailable."""
