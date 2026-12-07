"""PostgreSQL backing store for reusable Telegram audio files."""

from __future__ import annotations

import asyncio
import logging
import time

import asyncpg

from app.core.config import Settings
from app.modules.youtube.domain.ports import FileIdCachePort

logger = logging.getLogger(__name__)
_DB_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError, ValueError)
_QUERY_TIMEOUT = 2
_CREATE_TABLE = """
    CREATE TABLE IF NOT EXISTS audio_cache (
        video_id TEXT PRIMARY KEY,
        file_id TEXT NOT NULL,
        title TEXT NOT NULL
    )
"""


class PostgresFileIdCache:
    """Keep hot IDs locally and retain successful uploads across restarts."""

    def __init__(self, local_cache: FileIdCachePort) -> None:
        self._local = local_cache
        self._dsn: str | None = None
        self._pool: asyncpg.Pool | None = None
        self._pool_lock = asyncio.Lock()
        self._retry_at = 0.0

    async def start(self, settings: Settings | None = None) -> None:
        if settings is not None and settings.database_url is not None:
            self._dsn = settings.database_url.get_secret_value().strip()
            await self._get_pool()

    async def close(self) -> None:
        self._dsn = None
        async with self._pool_lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            try:
                await asyncio.wait_for(pool.close(), timeout=_QUERY_TIMEOUT)
            except TimeoutError:
                pool.terminate()

    async def _get_pool(self) -> asyncpg.Pool | None:
        if self._pool is not None or not self._dsn or time.monotonic() < self._retry_at:
            return self._pool
        async with self._pool_lock:
            if self._pool is not None or not self._dsn or time.monotonic() < self._retry_at:
                return self._pool
            pool = None
            try:
                async with asyncio.timeout(3):
                    pool = await asyncpg.create_pool(
                        self._dsn, min_size=1, max_size=2, timeout=_QUERY_TIMEOUT,
                        command_timeout=_QUERY_TIMEOUT,
                    )
                    await pool.execute(_CREATE_TABLE)
                self._pool = pool
            except _DB_ERRORS as exc:
                self._retry_at = time.monotonic() + 15
                logger.warning("PostgreSQL audio cache unavailable", extra={"error_type": type(exc).__name__})
                return None
            finally:
                if pool is not None and self._pool is None:
                    pool.terminate()
            logger.info("PostgreSQL audio cache ready")
            return pool

    async def get(self, video_id: str) -> str | None:
        local_id = await self._local.get(video_id)
        if local_id is not None:
            return local_id
        pool = await self._get_pool()
        if pool is None:
            return None
        try:
            async with pool.acquire(timeout=_QUERY_TIMEOUT) as conn:
                row = await conn.fetchrow("SELECT file_id, title FROM audio_cache WHERE video_id = $1", video_id)
        except _DB_ERRORS as exc:
            logger.warning("PostgreSQL audio cache lookup failed", extra={"error_type": type(exc).__name__})
            return None
        if row is None:
            return None
        await self._local.set(video_id, row["file_id"], row["title"])
        return row["file_id"]

    async def set(self, video_id: str, file_id: str, title: str) -> None:
        await self._local.set(video_id, file_id, title)
        await self._execute(
            """INSERT INTO audio_cache (video_id, file_id, title) VALUES ($1, $2, $3)
               ON CONFLICT (video_id) DO UPDATE SET file_id = EXCLUDED.file_id, title = EXCLUDED.title""",
            video_id, file_id, title,
        )

    async def invalidate(self, video_id: str, rejected_file_id: str) -> None:
        await self._local.invalidate(video_id, rejected_file_id)
        await self._execute(
            "DELETE FROM audio_cache WHERE video_id = $1 AND file_id = $2",
            video_id, rejected_file_id,
        )

    async def _execute(self, sql: str, *args: str) -> None:
        pool = await self._get_pool()
        if pool is None:
            return
        try:
            async with pool.acquire(timeout=_QUERY_TIMEOUT) as conn:
                await conn.execute(sql, *args)
        except _DB_ERRORS as exc:
            logger.warning("PostgreSQL audio cache write failed", extra={"error_type": type(exc).__name__})
