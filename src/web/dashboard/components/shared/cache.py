"""Caches of the dashboard: a TTL box for the loaders of a tab, and the text of the data files (T-180).

``TTLDataCache`` replaces the module-level ``_CACHE = {"ts": ..., "data": ...}`` +
``except NameError`` antipattern found across tab modules. Loaders stay as
plain functions; the cache box is explicit and supports ``force_refresh``
for the standard refresh button. ``read_text`` is how the loaders that read
a file on every render read it: from memory while the file does not change.
"""

import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.utils.logging import get_logger

logger = get_logger(__name__)


class TTLDataCache:
    """Cache the result of a loader callable for a fixed time-to-live.

    Args:
        ttl_seconds: How long a cached value stays fresh.
    """

    def __init__(self, ttl_seconds: float = 60.0):
        self.ttl_seconds = ttl_seconds
        self._value: Any = None
        self._loaded_at: float = 0.0
        self._has_value = False
        self._lock = threading.Lock()

    def get(self, loader: Callable[[], Any], force_refresh: bool = False) -> Any:
        """Return the cached value, invoking ``loader`` when stale.

        Args:
            loader: Zero-argument callable producing the data.
            force_refresh: Skip the cache and reload regardless of age.
        """
        with self._lock:
            if not force_refresh and self._has_value and (time.time() - self._loaded_at) < self.ttl_seconds:
                return self._value
        value = loader()
        with self._lock:
            self._value = value
            self._loaded_at = time.time()
            self._has_value = True
        return value

    def invalidate(self) -> None:
        """Drop the cached value so the next ``get`` reloads."""
        with self._lock:
            self._has_value = False
            self._value = None


def get_timestamp() -> float:
    """Return the current epoch timestamp (seam for tests)."""
    return time.time()


# --- The text of a file, kept while the file does not change (T-180) ---
#
# The loaders that read their JSON on every render each went to the volume for it, and the stalls of the row were,
# on paper, the disk. They read through here now: one stat per read, the disk only when the file changed, and a
# line in the log when a read is slow, which is the evidence the row never had. Each caller parses the text it
# gets: nothing is shared but the bytes, so no tab can corrupt the data of another.

READ_CACHE_ENTRIES = 64
SLOW_READ_SECONDS = 0.2


class FileContentCache:
    """The text of files as they were last read, kept while their size and modification time stay the same.

    Args:
        max_entries: Files kept, the least recently read dropped first.
        slow_seconds: A read that takes this long leaves a WARNING in the log.
    """

    def __init__(self, max_entries: int = READ_CACHE_ENTRIES, slow_seconds: float = SLOW_READ_SECONDS) -> None:
        self.max_entries = max_entries
        self.slow_seconds = slow_seconds
        self._entries: OrderedDict[tuple[str, str], tuple[tuple[int, int], str]] = OrderedDict()
        self._lock = threading.Lock()

    def read_text(self, path: Path | str, encoding: str = "utf-8") -> str:
        """``Path(path).read_text(encoding)`` through the cache; the same exceptions when the file is gone.

        The file is stated first: the size and modification time of the cached read answer from memory, anything
        else reads again. A file rewritten between the two is read once more on the next call, under its new stamp.
        """
        target = Path(path)
        key = (os.path.abspath(target), encoding)
        try:
            stat = target.stat()
        except OSError:
            with self._lock:
                self._entries.pop(key, None)
            raise
        stamp = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] == stamp:
                self._entries.move_to_end(key)
                return entry[1]
        started = time.perf_counter()
        text = target.read_text(encoding=encoding)
        seconds = time.perf_counter() - started
        if seconds >= self.slow_seconds:
            logger.warning("Dashboard: reading %s took %.0f ms (%.1f KB)", target.name, seconds * 1000, stat.st_size / 1024)
        with self._lock:
            self._entries[key] = (stamp, text)
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
        return text

    def clear(self) -> None:
        """Forget every file: the next read of each goes to the disk."""
        with self._lock:
            self._entries.clear()


_file_text = FileContentCache()


def read_text(path: Path | str, encoding: str = "utf-8") -> str:
    """The text of a data file of the dashboard, through the cache of the process (``FileContentCache``)."""
    return _file_text.read_text(path, encoding)
