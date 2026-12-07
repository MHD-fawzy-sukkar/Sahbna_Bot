"""Bounded Telegram audio file_id cache with optional disk persistence."""

from __future__ import annotations

import logging
import sqlite3
from collections import OrderedDict
from contextlib import closing
from pathlib import Path

logger = logging.getLogger(__name__)


class InMemoryFileIdCache:
    """Implements `FileIdCachePort` with bounded LRU eviction."""

    def __init__(self, max_entries: int = 500, path: Path | None = None) -> None:
        self._max_entries = max(1, max_entries)
        self._store: OrderedDict[str, str] = OrderedDict()
        self._path = path
        if path is not None:
            try:
                with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS audio_cache "
                        "(video_id TEXT PRIMARY KEY, file_id TEXT NOT NULL, used INTEGER NOT NULL)"
                    )
                    rows = db.execute(
                        "SELECT video_id, file_id FROM audio_cache ORDER BY used DESC LIMIT ?",
                        (self._max_entries,),
                    ).fetchall()
                self._store.update(reversed(rows))
            except sqlite3.Error:
                logger.warning("Could not open Telegram audio cache; using memory", exc_info=True)
                self._path = None

    def _write(
        self, statement: str, values: tuple[str, ...] = (), *, prune: bool = False
    ) -> None:
        if self._path is None:
            return
        try:
            with closing(sqlite3.connect(self._path, timeout=0.25)) as db, db:
                db.execute(statement, values)
                if prune:
                    db.execute(
                        "DELETE FROM audio_cache WHERE video_id IN ("
                        "SELECT video_id FROM audio_cache ORDER BY used DESC LIMIT -1 OFFSET ?)",
                        (self._max_entries,),
                    )
        except sqlite3.Error:
            logger.warning("Could not update Telegram audio cache on disk", exc_info=True)

    async def get(self, video_id: str) -> str | None:
        file_id = self._store.get(video_id)
        if file_id is not None:
            self._store.move_to_end(video_id)
            self._write(
                "UPDATE audio_cache SET used = (SELECT MAX(used) + 1 FROM audio_cache) "
                "WHERE video_id = ?",
                (video_id,),
            )
        return file_id

    async def set(self, video_id: str, file_id: str, title: str) -> None:
        self._store[video_id] = file_id
        self._store.move_to_end(video_id)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)
        self._write(
            "INSERT OR REPLACE INTO audio_cache (video_id, file_id, used) VALUES "
            "(?, ?, (SELECT COALESCE(MAX(used), 0) + 1 FROM audio_cache))",
            (video_id, file_id),
            prune=True,
        )

    async def invalidate(self, video_id: str, rejected_file_id: str) -> None:
        if self._store.get(video_id) == rejected_file_id:
            self._store.pop(video_id, None)
        self._write("DELETE FROM audio_cache WHERE video_id = ? AND file_id = ?", (video_id, rejected_file_id))

    def clear(self) -> None:
        self._store.clear()
        self._write("DELETE FROM audio_cache")
