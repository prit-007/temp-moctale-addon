"""Persistent TTL cache and token-bucket rate limiter for the add-on."""

from __future__ import annotations

import os
import pickle
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

DEFAULT_CACHE_PATH = os.environ.get(
    "CACHE_PATH",
    str(Path.home() / ".local" / "state" / "moctale-stremio-addon" / "cache.sqlite3"),
)


class PersistentCache:
    def __init__(self, path: str = DEFAULT_CACHE_PATH, default_ttl: int = 3600) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.default_ttl = default_ttl
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS cache "
            "(key TEXT PRIMARY KEY, value BLOB NOT NULL, expires REAL NOT NULL)"
        )
        self._conn.commit()

    def get(self, key: str) -> Any | None:
        value, expired = self.get_with_stale(key)
        return None if expired or value is None else value

    def get_with_stale(self, key: str) -> tuple[Any | None, bool]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value, expires FROM cache WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return None, False
        return pickle.loads(row[0]), row[1] <= time.time()

    def set(self, key: str, value: Any, ttl: int | None = None) -> Any:
        blob = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        expires = time.time() + (self.default_ttl if ttl is None else ttl)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO cache (key, value, expires) VALUES (?, ?, ?)",
                (key, blob, expires),
            )
            self._conn.commit()
        return value

    def delete(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM cache WHERE key = ?", (key,))
            self._conn.commit()

    def clear_expired(self) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM cache WHERE expires <= ?", (time.time(),)
            )
            self._conn.commit()
            return cursor.rowcount


class RateLimiter:
    def __init__(self, rate: float, capacity: int | None = None) -> None:
        self.interval = 1.0 / rate
        self.capacity = capacity or max(1, int(rate))
        self._tokens = float(self.capacity)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(
                    self.capacity, self._tokens + (now - self._last) / self.interval
                )
                self._last = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                delay = (1 - self._tokens) * self.interval
            time.sleep(delay)


_inflight: set[str] = set()
_inflight_lock = threading.Lock()


def cached_or_refresh(
    cache: PersistentCache,
    key: str,
    producer: Callable[[], Any],
    ttl: int | None = None,
) -> Any:
    value, expired = cache.get_with_stale(key)
    if value is not None and not expired:
        return value

    with _inflight_lock:
        running = key in _inflight
        if not running and value is None:
            _inflight.add(key)

    if not running:
        try:
            fresh = producer()
            cache.set(key, fresh, ttl)
            return fresh
        finally:
            with _inflight_lock:
                _inflight.discard(key)

    if value is not None:
        def refresh() -> None:
            try:
                cache.set(key, producer(), ttl)
            finally:
                with _inflight_lock:
                    _inflight.discard(key)

        threading.Thread(target=refresh, daemon=True).start()
        return value

    while True:
        value, expired = cache.get_with_stale(key)
        if value is not None and not expired:
            return value
        time.sleep(0.05)
