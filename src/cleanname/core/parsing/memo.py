"""Memoisation of the release parser (no Qt).

A parse result only depends on ``(second opinion active, is_dir, stem)``. Two levels:

* L1: a bounded in-memory dict (thread-safe). Lookups return deep copies and stores keep their own
  copy, because callers mutate releases in place (``cleaner.display_title``).
* L2: ``parse_cache.sqlite`` in the application support folder, loaded lazily into L1 on first use
  and written in one transaction per analysis (:func:`flush`). Any L2 error is logged and L2 is
  skipped for the rest of the process: parsing never breaks because of it.

:func:`prefetch` fills L1 for a list of names, inline for a few and in a process pool (spawn) for
many, since guessit costs about 10 ms per name.
"""

from __future__ import annotations

import atexit
import copy
import json
import logging
import multiprocessing
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from contextlib import closing
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING

from cleanname.core.analysis_cache import release_from_data, release_to_data
from cleanname.core.config import app_support_dir
from cleanname.core.models import ReleaseInfo

if TYPE_CHECKING:
    from cleanname.core.parsing import CompositeParser

log = logging.getLogger(__name__)

PARSE_CACHE_VERSION = "1"
#: maximum number of entries kept in memory
L1_MAX = 200_000
#: below this number of names to parse, the pool is not worth its start-up cost
PARALLEL_MIN = 150
#: names sent to a pool process at once
CHUNK_SIZE = 64
#: tests switch the pool off
PARALLEL_ENABLED = True
#: seconds to wait for a locked L2 file
L2_TIMEOUT = 2.0

Key = tuple[bool, bool, str]  # (second opinion active, is_dir, stem)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS parses(
    active INTEGER NOT NULL, is_dir INTEGER NOT NULL, stem TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(active, is_dir, stem)) WITHOUT ROWID;
"""


def cache_path() -> Path:
    """Location of the persistent cache, resolved at call time (``CLEANNAME_HOME`` aware)."""
    return app_support_dir() / "parse_cache.sqlite"


def _version(active: bool) -> str:
    from cleanname import __version__

    parts = [PARSE_CACHE_VERSION, __version__, _dist_version("guessit")]
    if active:
        parts.append(_dist_version("neurelease"))
    return "|".join(parts)


def _dist_version(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return "none"


class _Memo:
    """L1 + L2 state of the process."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        """Forget L1 and the pending writes; L2 is loaded again at the next use."""
        with self.lock:
            self.l1: dict[Key, ReleaseInfo | str] = {}  # str: serialised, decoded on first lookup
            self.pending: dict[Key, None] = {}
            self.loaded_path: Path | None = None
            self.l2_broken = False

    # -- L2 ---------------------------------------------------------------------------------
    def _connect(self, path: Path) -> sqlite3.Connection:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=L2_TIMEOUT)
        conn.executescript(_SCHEMA)
        for active in (False, True):  # a version change wipes the entries of that flavour
            version = _version(active)
            row = conn.execute("SELECT value FROM meta WHERE key=?", (f"version{int(active)}",)).fetchone()
            if row is None or row[0] != version:
                conn.execute("DELETE FROM parses WHERE active=?", (int(active),))
                conn.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (f"version{int(active)}", version))
        conn.commit()
        return conn

    def ensure_loaded(self) -> None:
        """Bulk-load L2 into L1 the first time (and whenever the cache location changed)."""
        with self.lock:
            path = cache_path()
            if self.loaded_path == path or self.l2_broken:
                return
            self.loaded_path = path
            try:
                with closing(self._connect(path)) as conn:
                    for active, is_dir, stem, data in conn.execute(
                            "SELECT active, is_dir, stem, data FROM parses LIMIT ?", (L1_MAX,)):
                        self.l1.setdefault((bool(active), bool(is_dir), stem), data)
            except (sqlite3.Error, OSError) as exc:
                self._broken(exc)

    def flush(self) -> None:
        """Write the entries stored since the last flush in one transaction."""
        with self.lock:
            if not self.pending or self.l2_broken:
                self.pending.clear()
                return
            rows = []
            for key in self.pending:
                value = self.l1.get(key)
                if isinstance(value, ReleaseInfo):
                    rows.append((int(key[0]), int(key[1]), key[2],
                                 json.dumps(release_to_data(value), ensure_ascii=False)))
            self.pending.clear()
            path = self.loaded_path or cache_path()
        try:
            with closing(self._connect(path)) as conn, conn:
                conn.executemany("INSERT OR REPLACE INTO parses VALUES(?,?,?,?)", rows)
        except (sqlite3.Error, OSError) as exc:
            with self.lock:
                self._broken(exc)

    def _broken(self, exc: Exception) -> None:
        log.warning("parse cache unavailable, continuing without it: %s", exc)
        self.l2_broken = True

    # -- L1 ---------------------------------------------------------------------------------
    def get(self, key: Key) -> ReleaseInfo | None:
        self.ensure_loaded()
        with self.lock:
            value = self.l1.get(key)
            if isinstance(value, str):
                try:
                    value = release_from_data(json.loads(value))
                except Exception:  # noqa: BLE001 - a damaged row is a miss
                    del self.l1[key]
                    return None
                self.l1[key] = value
            return None if value is None else copy.deepcopy(value)

    def has(self, key: Key) -> bool:
        self.ensure_loaded()
        with self.lock:
            return key in self.l1

    def put(self, key: Key, info: ReleaseInfo, *, own: bool = False) -> None:
        """Store the raw parser output (``own``: nobody else holds ``info``, no copy needed)."""
        stored = info if own else copy.deepcopy(info)
        with self.lock:
            if key not in self.l1 and len(self.l1) >= L1_MAX:
                self.l1.pop(next(iter(self.l1)))
            self.l1[key] = stored
            self.pending[key] = None


_MEMO = _Memo()


def reset() -> None:
    """Empty L1 (tests, simulated restart); L2 on disk is untouched."""
    _MEMO.reset()


def lookup(active: bool, is_dir: bool, stem: str) -> ReleaseInfo | None:
    """A private copy of the memoised release, or None."""
    return _MEMO.get((active, is_dir, stem))


def store(active: bool, is_dir: bool, stem: str, info: ReleaseInfo) -> None:
    """Memoise the raw parser output (a private copy is kept)."""
    _MEMO.put((active, is_dir, stem), info)


def flush() -> None:
    """Persist the new entries (one transaction); never raises."""
    try:
        _MEMO.flush()
    except Exception:  # noqa: BLE001 - L2 must never break the caller
        log.exception("parse cache flush failed")


# -- prefetch ---------------------------------------------------------------------------------

_POOL: ProcessPoolExecutor | None = None
_POOL_FLAG: bool | None = None
_POOL_LOCK = threading.Lock()


def _init_child(active: bool) -> None:
    from cleanname.core.parsing import get_parser

    get_parser(active)


def _parse_chunk(active: bool, chunk: list[tuple[bool, str]]) -> list[ReleaseInfo]:
    """Run in a pool process: raw parser output, without any memo."""
    from cleanname.core.parsing import get_parser

    parser = get_parser(active)
    return [parser.parse_raw(stem, is_dir=is_dir) for is_dir, stem in chunk]


def _get_pool(active: bool) -> ProcessPoolExecutor:
    global _POOL, _POOL_FLAG
    with _POOL_LOCK:
        if _POOL is not None and _POOL_FLAG != active:
            _POOL.shutdown(wait=False, cancel_futures=True)
            _POOL = None
        if _POOL is None:
            workers = max(1, min(6, (os.cpu_count() or 2) - 1))
            _POOL = ProcessPoolExecutor(
                max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                initializer=_init_child, initargs=(active,))
            _POOL_FLAG = active
        return _POOL


def shutdown_pool() -> None:
    """Stop the pool without waiting for it (quit must never hang)."""
    global _POOL, _POOL_FLAG
    with _POOL_LOCK:
        pool, _POOL, _POOL_FLAG = _POOL, None, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


atexit.register(shutdown_pool)


def _chunks(names: list[tuple[bool, str]]) -> Iterable[list[tuple[bool, str]]]:
    for start in range(0, len(names), CHUNK_SIZE):
        yield names[start:start + CHUNK_SIZE]


def _cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def _prefetch_inline(parser: CompositeParser, active: bool, misses: list[tuple[bool, str]],
                     cancel: threading.Event | None,
                     progress: Callable[[int, int], None] | None) -> bool:
    total = len(misses)
    for done, (is_dir, stem) in enumerate(misses, 1):
        if _cancelled(cancel):
            return False
        parser.parse(stem, is_dir=is_dir)  # stores into the memo
        if progress is not None and (done % CHUNK_SIZE == 0 or done == total):
            progress(done, total)
    return True


def _prefetch_pool(active: bool, misses: list[tuple[bool, str]], cancel: threading.Event | None,
                   progress: Callable[[int, int], None] | None) -> bool | None:
    """True: done; False: cancelled; None: the pool failed (the caller parses inline)."""
    total, done = len(misses), 0
    try:
        pool = _get_pool(active)
        futures: dict[Future[list[ReleaseInfo]], list[tuple[bool, str]]] = {
            pool.submit(_parse_chunk, active, chunk): chunk for chunk in _chunks(misses)}
        pending = set(futures)
        while pending:
            finished, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
            for fut in finished:
                for (is_dir, stem), info in zip(futures[fut], fut.result(), strict=True):
                    _MEMO.put((active, is_dir, stem), info, own=True)
                done += len(futures[fut])
                if progress is not None:
                    progress(done, total)
            if pending and _cancelled(cancel):
                for fut in pending:
                    fut.cancel()
                return False
        return True
    except Exception as exc:  # noqa: BLE001 - broken pool, pickling error...: parse inline instead
        log.warning("parallel parsing failed, falling back to inline: %s", exc)
        shutdown_pool()
        return None


def prefetch(parser: CompositeParser, keys: Iterable[tuple[bool, str]], *,
             cancel: threading.Event | None = None,
             progress: Callable[[int, int], None] | None = None) -> bool:
    """Parse the names not memoised yet, so later ``parser.parse`` calls are lookups.

    ``keys`` are ``(is_dir, stem)`` pairs. Parallel above :data:`PARALLEL_MIN` misses. Returns False
    when cancelled. A parser that does not memoise is left alone.
    """
    if not getattr(parser, "memoize", False):
        return True
    active = parser.second_opinion_active
    seen: set[tuple[bool, str]] = set()
    misses: list[tuple[bool, str]] = []
    for key in keys:
        if key not in seen:
            seen.add(key)
            if not _MEMO.has((active, key[0], key[1])):
                misses.append(key)
    if not misses:
        return True
    try:
        if PARALLEL_ENABLED and len(misses) >= PARALLEL_MIN:
            outcome = _prefetch_pool(active, misses, cancel, progress)
            if outcome is not None:
                return outcome
            misses = [m for m in misses if not _MEMO.has((active, m[0], m[1]))]
        return _prefetch_inline(parser, active, misses, cancel, progress)
    finally:
        flush()
