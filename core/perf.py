"""Performance helpers shared by the data and service layers.

No Streamlit, no storage, no secrets. Log lines contain only a label and a duration,
never content.

1. read_scope(): a per-run cache. app.py opens one scope around each page run; repository
   reads wrapped with ScopedReads are memoized inside it and the cache is dropped when the run
   ends. Any database write (see db.database.connection) clears it at once, so a read after a
   write always sees fresh data. Outside a scope (callbacks, scripts) nothing is cached.
2. LRUCache: a small thread-safe bounded cache for pure, content-keyed computations.
3. timed / timed_call: lightweight duration logging (DEBUG when quiet, WARNING when slow).
4. seconds_since: age of a stored UTC timestamp (used for short re-run cooldowns).
"""

from __future__ import annotations

import copy
import functools
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Iterator

from core.logging_setup import get_logger

logger = get_logger("perf")

SLOW_MS = 500  # anything slower is logged as a warning

_MISSING = object()
_local = threading.local()


# ------------------------------------------------------------ per-run scope


@contextmanager
def read_scope() -> Iterator[None]:
    """Open a fresh per-run read cache for the current thread. Always discarded on exit."""
    previous = getattr(_local, "scope", None)
    _local.scope = {}
    try:
        yield
    finally:
        _local.scope = previous


def invalidate_scope() -> None:
    """Forget everything cached in the current run (call after any write)."""
    scope = getattr(_local, "scope", None)
    if scope:
        scope.clear()


def scoped(key: Any, loader: Callable[[], Any], copy_result: bool = True) -> Any:
    """Return loader()'s result, memoized for the current run. Without a scope, just call loader()."""
    scope = getattr(_local, "scope", None)
    if scope is None:
        return loader()
    value = scope.get(key, _MISSING)
    if value is _MISSING:
        value = loader()
        scope[key] = value
    return copy.deepcopy(value) if copy_result else value


class ScopedReads:
    """Wrap a repository so the named read methods are memoized for the current run.

    Writes pass straight through. Results are deep-copied on the way out so callers can't
    corrupt the cache, except for methods listed in `shared` (large, read-only results).
    """

    def __init__(self, target: Any, reads: Iterable[str], shared: Iterable[str] = ()) -> None:
        self._target = target
        self._reads = frozenset(reads)
        self._shared = frozenset(shared)
        self._namespace = type(target).__name__

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._target, name)
        if name not in self._reads or not callable(attribute):
            return attribute

        def call(*args: Any, **kwargs: Any) -> Any:
            key = (self._namespace, name, args, tuple(sorted(kwargs.items())))
            try:
                hash(key)
            except TypeError:  # unhashable arguments: don't cache
                return attribute(*args, **kwargs)
            return scoped(key, lambda: attribute(*args, **kwargs), copy_result=name not in self._shared)

        return call


# ------------------------------------------------------------------ LRU


class LRUCache:
    """Small thread-safe least-recently-used cache."""

    def __init__(self, size: int = 64) -> None:
        self._size = max(1, size)
        self._items: OrderedDict[Any, Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any | None:
        with self._lock:
            value = self._items.get(key, _MISSING)
            if value is _MISSING:
                return None
            self._items.move_to_end(key)
            return value

    def put(self, key: Any, value: Any) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)


# --------------------------------------------------------------- timing


@contextmanager
def timed(label: str, quiet: bool = False) -> Iterator[None]:
    """Log how long the block took. quiet=True logs at DEBUG (still a WARNING if slow)."""
    started = time.perf_counter()
    try:
        yield
    finally:
        milliseconds = int((time.perf_counter() - started) * 1000)
        if milliseconds >= SLOW_MS:
            logger.warning("%s took %d ms (slow)", label, milliseconds)
        elif quiet:
            logger.debug("%s took %d ms", label, milliseconds)
        else:
            logger.info("%s took %d ms", label, milliseconds)


def timed_call(label: str, quiet: bool = False) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator form of timed()."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with timed(label, quiet):
                return func(*args, **kwargs)

        return wrapper

    return decorator


def seconds_since(iso_value: str) -> float | None:
    """Seconds since a stored UTC timestamp, or None if it can't be read."""
    try:
        moment = datetime.fromisoformat(iso_value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - moment).total_seconds()
