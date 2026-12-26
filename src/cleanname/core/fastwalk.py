"""Directory listing built for network volumes (SMB, NFS...), no Qt.

On a NAS the cost is latency, not bandwidth: one round trip per directory and, with ``os.scandir`` + ``stat``,
one more per file (1.5-5 ms each, measured on SMB over a VPN). Two remedies, both here:

* the attributes come WITH the listing: ``getattrlistbulk(2)`` (what the Finder uses) returns the names, types,
  sizes, dates and inode numbers of a whole directory in one call; any other platform, volume or error falls back to
  ``os.scandir`` + ``lstat``;
* directories are listed on a pool of threads, ahead of the consumer (:class:`DirLister`) or in any order
  (:func:`walk`), so that the round trips overlap (about 4x on SMB with 8 threads).

The worker threads are daemons: a thread stuck on a dead mount never keeps the interpreter from exiting.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import math
import os
import queue
import struct
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, CancelledError, Future, wait
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any

__all__ = ["DirLister", "Entry", "bulk_available", "list_dir", "walk"]


@dataclass(frozen=True, slots=True)
class Entry:
    """One directory entry with its ``lstat`` attributes (None where they could not be read).

    ``is_dir`` is a real folder (never a link to one); ``size`` is None for folders. For any other entry,
    ``mtime_ns is None`` means that its attributes could not be read.
    """

    name: str
    path: str
    is_dir: bool
    is_symlink: bool
    size: int | None
    mtime_ns: int | None
    birthtime_ns: int | None
    dev: int | None
    ino: int | None


# -- getattrlistbulk(2) (macOS) ------------------------------------------------------------------------------
_ATTR_BIT_MAP_COUNT = 5
_CMN_NAME, _CMN_DEVID, _CMN_OBJTYPE = 0x00000001, 0x00000002, 0x00000008
_CMN_CRTIME, _CMN_MODTIME, _CMN_FILEID = 0x00000200, 0x00000400, 0x02000000
_CMN_ADDEDTIME, _CMN_ERROR, _CMN_RETURNED_ATTRS = 0x10000000, 0x20000000, 0x80000000  # Finder's "Date Added"
_FILE_DATALENGTH = 0x00000200
_VDIR, _VLNK = 2, 5
_BUFFER_SIZE = 256 * 1024
_REQUEST = (_CMN_RETURNED_ATTRS | _CMN_NAME | _CMN_DEVID | _CMN_OBJTYPE | _CMN_CRTIME | _CMN_MODTIME
            | _CMN_FILEID | _CMN_ADDEDTIME | _CMN_ERROR)

_U32, _I32, _U64, _I64 = struct.Struct("<I"), struct.Struct("<i"), struct.Struct("<Q"), struct.Struct("<q")
_SET, _REF, _TS = struct.Struct("<5I"), struct.Struct("<iI"), struct.Struct("<qq")


class _Attrlist(ctypes.Structure):
    _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_uint16), ("commonattr", ctypes.c_uint32),
                ("volattr", ctypes.c_uint32), ("dirattr", ctypes.c_uint32), ("fileattr", ctypes.c_uint32),
                ("forkattr", ctypes.c_uint32)]


class _BulkUnavailable(Exception):
    """The volume (or the platform) does not do ``getattrlistbulk``: list the plain way."""


def _load() -> Callable[..., int] | None:
    if sys.platform != "darwin":
        return None
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
        fn = libc.getattrlistbulk
    except (OSError, AttributeError):
        return None
    fn.argtypes = [ctypes.c_int, ctypes.POINTER(_Attrlist), ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint64]
    fn.restype = ctypes.c_int
    return fn  # type: ignore[no-any-return]


_getattrlistbulk = _load()


def _load_single() -> Callable[..., int] | None:
    if sys.platform != "darwin":
        return None
    try:
        fn = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True).getattrlist
    except (OSError, AttributeError):
        return None
    fn.argtypes = [ctypes.c_char_p, ctypes.POINTER(_Attrlist), ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong]
    fn.restype = ctypes.c_int
    return fn  # type: ignore[no-any-return]


_getattrlist = _load_single()


def added_ns(path: str) -> int | None:
    """Finder's "Date Added" of ``path`` (ATTR_CMN_ADDEDTIME, ns; a link is not followed): None when the
    platform or the volume does not give it."""
    if _getattrlist is None:
        return None
    alist = _Attrlist(_ATTR_BIT_MAP_COUNT, 0, _CMN_RETURNED_ATTRS | _CMN_ADDEDTIME, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(64)
    if _getattrlist(os.fsencode(path), ctypes.byref(alist), buf, 64, 1) != 0:  # 1 = FSOPT_NOFOLLOW
        return None
    common = _SET.unpack_from(buf, 4)[0]
    if not common & _CMN_ADDEDTIME:
        return None
    sec, nsec = _TS.unpack_from(buf, 24)
    return sec * 1_000_000_000 + nsec


def bulk_available() -> bool:
    """Can this platform list a directory with its attributes in one call?"""
    return _getattrlistbulk is not None


def _birthtime_ns(st: os.stat_result) -> int | None:
    ns = getattr(st, "st_birthtime_ns", None)
    if ns is None:
        seconds = getattr(st, "st_birthtime", None)
        if seconds is None or not math.isfinite(seconds):
            return None
        ns = int(seconds * 1e9)
    return int(ns)


def _entry_from_lstat(name: str, path: str) -> Entry:
    """An entry read the plain way (one ``lstat``): the fallback for what the bulk call did not return."""
    try:
        st = os.lstat(path)
    except OSError:
        return Entry(name, path, False, False, None, None, None, None, None)
    import stat as _stat

    link, folder = _stat.S_ISLNK(st.st_mode), _stat.S_ISDIR(st.st_mode)
    return Entry(name, path, folder, link, None if folder else st.st_size, st.st_mtime_ns,
                 added_ns(path) or _birthtime_ns(st), st.st_dev, st.st_ino)


def _parse(buf: Any, count: int, directory: str, out: list[Entry]) -> None:
    base = ctypes.addressof(buf)
    off = 0
    for _ in range(count):
        (length,) = _U32.unpack_from(buf, off)
        pos = off + 4
        common, _vol, _dir, fileattr, _fork = _SET.unpack_from(buf, pos)
        pos += 20
        error = 0
        if common & _CMN_ERROR:
            (error,) = _U32.unpack_from(buf, pos)
            pos += 4
        name: str | None = None
        dev = objtype = birth = mtime = ino = size = None
        if common & _CMN_NAME:
            data_offset, name_len = _REF.unpack_from(buf, pos)
            name = os.fsdecode(ctypes.string_at(base + pos + data_offset, max(name_len - 1, 0)))
            pos += 8
        if common & _CMN_DEVID:
            (dev,) = _I32.unpack_from(buf, pos)
            pos += 4
        if common & _CMN_OBJTYPE:
            (objtype,) = _U32.unpack_from(buf, pos)
            pos += 4
        if common & _CMN_CRTIME:
            sec, nsec = _TS.unpack_from(buf, pos)
            birth = sec * 1_000_000_000 + nsec
            pos += 16
        if common & _CMN_MODTIME:
            sec, nsec = _TS.unpack_from(buf, pos)
            mtime = sec * 1_000_000_000 + nsec
            pos += 16
        if common & _CMN_FILEID:
            (ino,) = _U64.unpack_from(buf, pos)
            pos += 8
        if common & _CMN_ADDEDTIME:  # the volume may not supply it (SMB...): the creation date stays
            sec, nsec = _TS.unpack_from(buf, pos)
            birth = sec * 1_000_000_000 + nsec
            pos += 16
        if fileattr & _FILE_DATALENGTH:
            (size,) = _I64.unpack_from(buf, pos)
            pos += 8
        off += length
        if name is None:
            continue
        path = os.path.join(directory, name)
        if (error or objtype is None or mtime is None or dev is None or ino is None
                or (objtype != _VDIR and size is None)):  # attributes that did not come: ask for them
            out.append(_entry_from_lstat(name, path))
            continue
        folder = objtype == _VDIR
        out.append(Entry(name, path, folder, objtype == _VLNK, None if folder else size, mtime, birth, dev, ino))


def _list_bulk(path: str) -> list[Entry]:
    assert _getattrlistbulk is not None
    alist = _Attrlist(_ATTR_BIT_MAP_COUNT, 0, _REQUEST, 0, 0, _FILE_DATALENGTH, 0)
    buf = ctypes.create_string_buffer(_BUFFER_SIZE)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        out: list[Entry] = []
        while True:
            count = _getattrlistbulk(fd, ctypes.byref(alist), buf, _BUFFER_SIZE, 0)
            if count < 0:
                err = ctypes.get_errno()
                if err in (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS):
                    raise _BulkUnavailable(err)
                raise OSError(err, os.strerror(err), path)
            if count == 0:
                return out
            _parse(buf, count, path, out)
    finally:
        os.close(fd)


def _list_scandir(path: str, stat_dirs: bool) -> list[Entry]:
    out: list[Entry] = []
    with os.scandir(path) as it:
        for e in it:
            try:
                link = e.is_symlink()
                folder = (not link) and e.is_dir(follow_symlinks=False)
            except OSError:
                link, folder = True, False  # a type that cannot be read counts as a link (the walkers skip those)
            size = mtime = birth = dev = ino = None
            if stat_dirs or not folder:
                try:
                    st = e.stat(follow_symlinks=False)
                    size, mtime, birth, dev, ino = (None if folder else st.st_size, st.st_mtime_ns,
                                                    added_ns(e.path) or _birthtime_ns(st), st.st_dev, st.st_ino)
                except OSError:
                    pass
            out.append(Entry(e.name, e.path, folder, link, size, mtime, birth, dev, ino))
    return out


def list_dir(path: str | os.PathLike[str], *, bulk: bool = True, stat_dirs: bool = True) -> list[Entry]:
    """The entries of ``path`` (no ``.``/``..``), in the file system's order, with their attributes.

    Raises ``OSError`` like ``os.scandir``. ``stat_dirs=False`` spares the plain fallback a ``stat`` per folder
    (the bulk call returns them for free).
    """
    where = os.fspath(path)
    if bulk and _getattrlistbulk is not None:
        try:
            return _list_bulk(where)
        except _BulkUnavailable:
            pass
    return _list_scandir(where, stat_dirs)


# -- thread pool and concurrent listing -------------------------------------------------------------------
class _Pool:
    """A minimal daemon thread pool (``ThreadPoolExecutor`` threads are joined at exit: a hung mount would hang the quit)."""

    def __init__(self, workers: int, name: str = "cleanname-walk") -> None:
        self._workers = max(1, workers)
        self._name = name
        self._queue: queue.SimpleQueue[tuple[Future[Any], Callable[..., Any], tuple[Any, ...]] | None] = queue.SimpleQueue()
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._closed = False

    def submit(self, fn: Callable[..., Any], *args: Any) -> Future[Any]:
        future: Future[Any] = Future()
        with self._lock:
            if self._closed:
                future.cancel()
                return future
            if len(self._threads) < self._workers:
                thread = threading.Thread(target=self._run, name=f"{self._name}-{len(self._threads)}", daemon=True)
                self._threads.append(thread)
                thread.start()
        self._queue.put((future, fn, args))
        return future

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            future, fn, args = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 - handed to whoever waits for the result
                future.set_exception(exc)

    def shutdown(self) -> None:
        """Cancel what has not started and let the idle threads end (a thread stuck in a call ends by itself)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            count = len(self._threads)
        try:
            while True:
                item = self._queue.get_nowait()
                if item is not None:
                    item[0].cancel()
        except queue.Empty:
            pass
        for _ in range(count):
            self._queue.put(None)


class DirLister:
    """Lists directories on a thread pool AHEAD of a consumer that keeps its own order.

    The consumer calls :meth:`prefetch` for the folders it will visit soon (typically the sub-folders of the one it
    has just received) and :meth:`get` when it reaches one: the listing is ready, or being made, or (never asked
    for) made in place. At most ``window`` listings are kept at once; ``prefetch`` beyond that does nothing.
    """

    def __init__(self, workers: int = 8, *, window: int = 64, bulk: bool = True, stat_dirs: bool = True,
                 lister: Callable[[str], list[Entry]] | None = None) -> None:
        self._pool = _Pool(workers)
        self._window = window
        self._lister = lister or (lambda p: list_dir(p, bulk=bulk, stat_dirs=stat_dirs))
        self._futures: dict[str, Future[list[Entry]]] = {}
        self._lock = threading.Lock()
        self._closed = False

    def prefetch(self, path: str | os.PathLike[str]) -> None:
        key = os.fspath(path)
        with self._lock:
            if self._closed or key in self._futures or len(self._futures) >= self._window:
                return
            self._futures[key] = self._pool.submit(self._lister, key)

    def get(self, path: str | os.PathLike[str], cancel: threading.Event | None = None) -> list[Entry]:
        """The listing of ``path`` (``OSError`` as ``os.scandir`` would raise it).

        With ``cancel``, waits by 0.2 s slices and raises ``concurrent.futures.CancelledError`` once it is set.
        """
        key = os.fspath(path)
        with self._lock:
            future = self._futures.pop(key, None)
        if future is None:
            if cancel is None:
                return self._lister(key)
            with self._lock:
                if self._closed:
                    raise CancelledError
            future = self._pool.submit(self._lister, key)
        if cancel is None:
            return future.result()
        while True:
            if cancel.is_set():
                future.cancel()
                raise CancelledError
            try:
                return future.result(timeout=0.2)
            except FutureTimeout:
                continue

    def forget(self, path: str | os.PathLike[str]) -> None:
        """Drop a listing the consumer will not use (frees a slot of the window)."""
        with self._lock:
            future = self._futures.pop(os.fspath(path), None)
        if future is not None:
            future.cancel()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            futures, self._futures = list(self._futures.values()), {}
        for future in futures:
            future.cancel()
        self._pool.shutdown()

    def __enter__(self) -> DirLister:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def walk(root: str | os.PathLike[str] | Iterable[str | os.PathLike[str]], *, workers: int = 8,
         descend: Callable[[Entry], bool] | None = None, cancel: threading.Event | None = None, bulk: bool = True,
         stat_dirs: bool = True, lister: Callable[[str], list[Entry]] | None = None,
         max_pending: int | None = None) -> Iterator[tuple[str, list[Entry] | OSError]]:
    """Every folder below ``root`` (a folder, or several; the roots included), listed concurrently, in COMPLETION order.

    Yields ``(folder, entries)``, or ``(folder, error)`` for a folder that could not be listed. ``descend(entry)``
    decides which sub-folders are entered (default: all); setting ``cancel`` ends the walk within ~0.2 s. The
    consumer's own work overlaps the listings still in flight; at most ``max_pending`` are asked ahead.
    """
    pool = _Pool(workers)
    list_one = lister or (lambda p: list_dir(p, bulk=bulk, stat_dirs=stat_dirs))
    limit = max_pending if max_pending is not None else max(4, workers * 8)
    roots = [os.fspath(root)] if isinstance(root, (str, os.PathLike)) else [os.fspath(r) for r in root]
    todo: deque[str] = deque(roots)
    pending: dict[Future[list[Entry]], str] = {}
    try:
        while todo or pending:
            while todo and len(pending) < limit:
                folder = todo.popleft()
                pending[pool.submit(list_one, folder)] = folder
            if cancel is not None and cancel.is_set():
                return
            done, _ = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
            for future in done:
                folder = pending.pop(future)
                try:
                    entries = future.result()
                except OSError as exc:
                    yield folder, exc
                    continue
                yield folder, entries
                todo.extend(e.path for e in entries if e.is_dir and (descend is None or descend(e)))
    finally:
        for future in pending:
            future.cancel()
        pool.shutdown()
