"""Cookie file resolution, read-only staging, and safe diagnostics for yt-dlp."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_COOKIE_CANDIDATES: tuple[Path, ...] = (
    Path("/etc/secrets/cookies.txt"),
    Path("cookies.txt"),
)
_YOUTUBE_AUTH_COOKIE_NAMES = frozenset({"SAPISID", "__Secure-3PSID", "LOGIN_INFO", "SID"})


def inspect_cookies_file(path: Path) -> dict[str, Any]:
    """Return safe, non-sensitive diagnostics about a cookies file."""
    info: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "readable": os.access(path, os.R_OK),
    }
    if not (info["exists"] and info["readable"]):
        return info

    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        info["read_error"] = type(exc).__name__
        return info

    stripped = raw.lstrip()
    lines = [line for line in raw.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    tab_lines = [line for line in lines if "\t" in line]

    found_auth_names: set[str] = set()
    has_youtube_domain = False
    for line in tab_lines:
        parts = line.split("\t")
        if len(parts) >= 6:
            domain = parts[0].lower()
            cookie_name = parts[5].strip()
            if "youtube.com" in domain:
                has_youtube_domain = True
                if cookie_name in _YOUTUBE_AUTH_COOKIE_NAMES:
                    found_auth_names.add(cookie_name)

    info.update(
        {
            "size_bytes": len(raw.encode("utf-8")),
            "looks_like_json": stripped.startswith("[") or stripped.startswith("{"),
            "netscape_cookie_lines": len(tab_lines),
            "has_youtube_domain": has_youtube_domain,
            "has_youtube_auth_cookies": bool(found_auth_names),
        }
    )
    return info


class CookieResolver:
    """Stage a file or multiline secret as a private, writable Netscape cookie file."""

    def __init__(self, explicit_path: str | None = None) -> None:
        self._explicit_path = explicit_path

    def resolve(self) -> Path | None:
        raw_path = self._explicit_path or os.getenv("YT_COOKIES_PATH")
        if raw_path:
            candidate = Path(raw_path).expanduser()
            if candidate.is_file() and os.access(candidate, os.R_OK):
                return candidate
            logger.warning(
                "YT_COOKIES_PATH configured but file is missing or unreadable",
                extra=inspect_cookies_file(candidate),
            )
            return None

        for candidate in _DEFAULT_COOKIE_CANDIDATES:
            if candidate.is_file():
                if os.access(candidate, os.R_OK):
                    return candidate
                logger.warning(
                    "Default cookies file exists but is unreadable",
                    extra=inspect_cookies_file(candidate),
                )
        return None

    def stage_writable_copy(self, temp_dir: Path, *, log_diagnostics: bool = False) -> Path | None:
        """Create a writable cookie file that is cleaned up with the request."""
        staged = temp_dir / "cookies.txt"
        secret = os.getenv("YT_COOKIES_TXT")
        if secret and not (self._explicit_path or os.getenv("YT_COOKIES_PATH")):
            header = secret.partition("\n")[0].strip().lstrip("\ufeff")
            if header not in {"# Netscape HTTP Cookie File", "# HTTP Cookie File"}:
                logger.warning("YT_COOKIES_TXT does not start with a Netscape cookie header")
                return None
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
                file.write(secret.lstrip("\ufeff"))
            if log_diagnostics:
                logger.info("Staged YouTube cookies from YT_COOKIES_TXT")
            return staged

        source = self.resolve()
        if source is None:
            if log_diagnostics:
                logger.info("No cookies.txt loaded for YouTube download")
            return None

        if log_diagnostics:
            logger.info("Loaded YouTube cookies file", extra=inspect_cookies_file(source))

        shutil.copyfile(source, staged)
        return staged
