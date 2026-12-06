"""Bounded in-memory LRU cache for Telegram audio file_ids."""

from __future__ import annotations

from collections import OrderedDict


class InMemoryFileIdCache:
    """Implements `FileIdCachePort` with bounded LRU eviction."""

    def __init__(self, max_entries: int = 500) -> None:
        self._max_entries = max(1, max_entries)
        self._store: OrderedDict[str, str] = OrderedDict()

    def get(self, video_id: str) -> str | None:
        file_id = self._store.get(video_id)
        if file_id is not None:
            self._store.move_to_end(video_id)
        return file_id

    def set(self, video_id: str, file_id: str) -> None:
        self._store[video_id] = file_id
        self._store.move_to_end(video_id)
        while len(self._store) > self._max_entries:
            self._store.popitem(last=False)

    def invalidate(self, video_id: str) -> None:
        self._store.pop(video_id, None)

    def clear(self) -> None:
        self._store.clear()
