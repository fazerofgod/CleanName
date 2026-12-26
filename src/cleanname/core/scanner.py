"""Read-only file scanner: turns dropped paths into MediaItems (never writes to disk)."""

from __future__ import annotations

import fnmatch
import hashlib
import math
import os
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from concurrent.futures import CancelledError
from pathlib import Path

from cleanname.core import fastwalk
from cleanname.core.config import Settings
from cleanname.core.models import NO_DATE, MediaItem, Mode, valid_added

_CHUNK = 1024 * 1024
WALK_WORKERS = 8  # folders listed at once (latency-bound on a NAS), same as library_index
BATCH_SECONDS = 0.4  # ``on_batch`` is called at least this often...
BATCH_ITEMS = 300  # ...or as soon as this many items were found


@dataclass(slots=True)
class SkippedEntry:
    """A path that was not turned into an item, with a human-readable reason."""

    path: Path
    reason: str


@dataclass(slots=True)
class ScanResult:
    items: list[MediaItem] = field(default_factory=list)
    skipped: list[SkippedEntry] = field(default_factory=list)
    duplicates: list[Path] = field(default_factory=list)
    #: real path of each duplicate (to find the session item it duplicates)
    duplicate_reals: dict[Path, str] = field(default_factory=dict)
    #: ids of the existing items a drop pinned to the Drops list (set by Session.add_paths)
    pinned_ids: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    limit_exceeded: bool = False
    #: real path of every item (computed once per folder, not once per item)
    reals: dict[Path, str] = field(default_factory=dict)
    #: every folder listed by the scan: ``{folder: {entry name: "d" folder, "f" file, "l" link / other}}``
    listing: dict[Path, dict[str, str]] = field(default_factory=dict)


class _Stop(Exception):
    """Internal: scan interrupted (cancelled or item limit reached)."""


def _sort_key(name: str) -> tuple[str, str]:
    return (name.casefold(), name)


def birthtime_ns(st: os.stat_result) -> int | None:
    """Creation date of a stat result in ns (``st_birthtime``, macOS): None when the platform has none,
    NO_DATE when the volume reports a placeholder or garbage instead of a date (see ``valid_added``)."""
    ns = getattr(st, "st_birthtime_ns", None)
    if ns is None:
        bt = getattr(st, "st_birthtime", None)
        if bt is None:
            return None
        if not math.isfinite(bt):
            return NO_DATE
        ns = int(bt * 1e9)
    return valid_added(int(ns)) or NO_DATE


def added_time_ns(path: Path | str, st: os.stat_result) -> int | None:
    """Finder's "Date Added" of a file (it changes when the file is moved into another folder); the
    creation date when the volume does not give it."""
    return valid_added(fastwalk.added_ns(str(path))) or birthtime_ns(st)


def _real(path: Path | str) -> str:
    return os.path.realpath(path)


class _Scanner:
    def __init__(self, settings: Settings, mode: Mode, existing: set[Path] | None,
                 cancel: threading.Event | None, progress: Callable[[int], None] | None,
                 allow_exceed_limit: bool, folder_behavior: str | None = None,
                 on_path: Callable[[Path, bool], None] | None = None,
                 on_batch: Callable[[list[MediaItem]], None] | None = None,
                 existing_real: set[str] | None = None) -> None:
        self.settings = settings
        self.on_path = on_path
        self.on_batch = on_batch
        self._batch_from = 0  # items before this index were already reported
        self._batch_time = time.monotonic()
        self.batches = 0
        self.scan = settings.scan
        self.cancel = cancel
        self.progress = progress
        self.allow_exceed = allow_exceed_limit
        self.behavior = folder_behavior or self.scan.folder_drop_behavior.get(
            mode.value, "both" if mode is Mode.PLEX else "contents")
        # ``existing_real`` is already resolved (no disk); ``existing`` is resolved here (disk).
        self.seen = set(existing_real or ())
        self.seen.update(_real(p) for p in (existing or ()))
        self.result = ScanResult()
        self._lister: fastwalk.DirLister | None = None

    # -- filters ---------------------------------------------------------------------------
    def _filtered(self, path: Path) -> str | None:
        """Reason to skip ``path`` by name (hidden or excluded), else None."""
        name = path.name
        if name.startswith(".") and not self.scan.include_hidden:
            return "hidden"
        for pattern in self.scan.exclude_patterns:
            if fnmatch.fnmatchcase(name, pattern):
                return f"excluded by pattern '{pattern}'"
        return None

    def _check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise _Stop

    def _skip(self, path: Path, reason: str) -> None:
        self.result.skipped.append(SkippedEntry(path, reason))

    def _add(self, path: Path, is_dir: bool, real: str | None = None,
             stat_of: tuple[int | None, int | None, int | None] | None = None) -> None:
        self._check_cancel()
        real = real if real is not None else _real(path)
        if real in self.seen:
            self.result.duplicates.append(path)
            self.result.duplicate_reals[path] = real
            return
        if len(self.result.items) >= self.scan.max_items and not self.allow_exceed:
            self.result.limit_exceeded = True
            raise _Stop
        self.seen.add(real)
        size, mtime, added = stat_of if stat_of is not None else self._stat(path, is_dir)
        self.result.reals[path] = real
        self.result.items.append(MediaItem(source=path, is_dir=is_dir, size=size, mtime=mtime, added=added))
        if self.progress is not None:
            self.progress(len(self.result.items))
        if self.on_batch is not None:
            self._flush_batch()

    def _flush_batch(self, *, force: bool = False) -> None:
        """Report the items found since the last report (every ~0.4 s or 300 items, and at the end)."""
        pending = len(self.result.items) - self._batch_from
        if pending <= 0 or self.on_batch is None:
            return
        now = time.monotonic()
        if force or pending >= BATCH_ITEMS or now - self._batch_time >= BATCH_SECONDS:
            batch = self.result.items[self._batch_from:]
            self._batch_from = len(self.result.items)
            self._batch_time = now
            self.batches += 1
            self.on_batch(batch)

    @staticmethod
    def _stat(path: Path, is_dir: bool) -> tuple[int | None, int | None, int | None]:
        """(size, mtime in ns, creation date in ns) of a file via lstat (read-only); None for folders
        or unreadable entries."""
        if is_dir:
            return None, None, None
        try:
            st = os.lstat(path)
            return st.st_size, st.st_mtime_ns, added_time_ns(path, st)
        except OSError:
            return None, None, None

    # -- traversal -------------------------------------------------------------------------
    def _lstat(self, path: Path) -> os.stat_result | None:
        try:
            return os.lstat(path)
        except FileNotFoundError:
            self._skip(path, "path does not exist")
        except OSError as exc:
            self._skip(path, f"cannot read: {exc.strerror or exc}")
        return None

    def _classify(self, path: Path) -> tuple[bool, bool] | None:
        """Return ``(is_dir, traversable)`` or None when the entry must be skipped."""
        st = self._lstat(path)
        if st is None:
            return None
        if stat.S_ISLNK(st.st_mode):
            if not self.scan.follow_symlinks:
                self._skip(path, "symbolic link (not followed)")
                return None
            try:
                target = os.stat(path)
            except OSError:
                self._skip(path, "broken symbolic link")
                return None
            if stat.S_ISDIR(target.st_mode):
                self._skip(path, "symbolic link to a folder (never traversed)")
                return None
            return False, False
        return stat.S_ISDIR(st.st_mode), stat.S_ISDIR(st.st_mode)

    def _classify_entry(self, entry: fastwalk.Entry, path: Path) -> tuple[bool, bool, tuple[int | None, int | None, int | None] | None, bool] | None:
        """``(is_dir, traversable, (size, mtime, added), is_link)`` from a listing entry (attributes came with
        the listing: no stat); None when the entry must be skipped."""
        if entry.is_symlink:
            return self._classify_link(path)
        if entry.is_dir:
            return True, True, (None, None, None), False
        if entry.mtime_ns is None:
            self._skip(path, "cannot read: attributes unavailable")
            return None
        bt = entry.birthtime_ns
        added = None if bt is None else (valid_added(bt) or NO_DATE)
        return False, False, (entry.size, entry.mtime_ns, added), False

    def _classify_link(self, path: Path) -> tuple[bool, bool, tuple[int | None, int | None, int | None] | None, bool] | None:
        if not self.scan.follow_symlinks:
            self._skip(path, "symbolic link (not followed)")
            return None
        try:
            target = os.stat(path)
        except OSError:
            self._skip(path, "broken symbolic link")
            return None
        if stat.S_ISDIR(target.st_mode):
            self._skip(path, "symbolic link to a folder (never traversed)")
            return None
        return False, False, None, True

    def _listing(self, folder: Path) -> list[fastwalk.Entry]:
        """Entries of ``folder`` (listed ahead on the pool when prefetched); cancel-aware; OSError as scandir."""
        assert self._lister is not None
        key = str(folder)
        self._lister.prefetch(key)
        try:
            return self._lister.get(key, self.cancel)
        except CancelledError:
            raise _Stop from None

    def _walk(self, folder: Path, depth: int, add_folders: bool, real_folder: str | None = None) -> None:
        try:
            entries = sorted(self._listing(folder), key=lambda e: _sort_key(e.name))
        except OSError as exc:
            self._skip(folder, f"cannot list folder: {exc.strerror or exc}")
            return
        if real_folder is None:
            real_folder = _real(folder)
        self.result.listing[folder] = {
            e.name: ("l" if e.is_symlink else "d" if e.is_dir else "f") for e in entries}
        assert self._lister is not None
        if depth < self.scan.max_depth:  # list the sub-folders ahead: the round trips overlap
            for entry in entries:
                if entry.is_dir and self._filtered(folder / entry.name) is None:
                    self._lister.prefetch(entry.path)
        for entry in entries:
            self._check_cancel()
            name = entry.name
            path = folder / name
            reason = self._filtered(path)
            if reason is not None:
                self._skip(path, reason)
                continue
            kind = self._classify_entry(entry, path)
            if kind is None:
                continue
            is_dir, traversable, stat_of, is_link = kind
            real = _real(path) if is_link else os.path.join(real_folder, name)
            if self.on_path is not None:
                self.on_path(path, is_dir)
            if is_dir:
                if add_folders:
                    self._add(path, True, real, stat_of)
                if traversable and depth < self.scan.max_depth:
                    self._walk(path, depth + 1, add_folders, real)
            else:
                self._add(path, False, real, stat_of)

    def _warn_library_roots(self, path: Path) -> None:
        real = Path(_real(path))
        for label, root in (("movies", self.settings.roots.movies), ("tv", self.settings.roots.tv)):
            if not root:
                continue
            root_real = Path(_real(root))
            if root_real == real or real in root_real.parents:
                self.result.warnings.append(
                    f"{path} is or contains the {label} library root ({root}): "
                    "items already organised may be proposed again")

    def run(self, paths: list[Path]) -> ScanResult:
        self._lister = fastwalk.DirLister(WALK_WORKERS, window=256)
        try:
            return self._run(paths)
        finally:
            self._lister.close()

    def _run(self, paths: list[Path]) -> ScanResult:
        try:
            for raw in paths:
                self._check_cancel()
                path = Path(raw)
                reason = self._filtered(path)
                if reason is not None:
                    self._skip(path, reason)
                    continue
                kind = self._classify(path)
                if kind is None:
                    continue
                is_dir, _ = kind
                if self.on_path is not None:
                    self.on_path(path, is_dir)
                if not is_dir:
                    self._add(path, False)
                    continue
                self._warn_library_roots(path)
                if self.behavior in ("itself", "both"):
                    self._add(path, True)
                if self.behavior in ("contents", "both"):
                    self._walk(path, 1, add_folders=True)
        except _Stop:
            pass
        if self.batches:  # a scan that never streamed has nothing to complete: its result is the whole
            self._flush_batch(force=True)
        return self.result


def scan(
    paths: list[Path], settings: Settings, mode: Mode, *,
    existing: set[Path] | None = None,
    cancel: threading.Event | None = None,
    progress: Callable[[int], None] | None = None,
    allow_exceed_limit: bool = False,
    folder_behavior: str | None = None,
    on_path: Callable[[Path, bool], None] | None = None,
    on_batch: Callable[[list[MediaItem]], None] | None = None,
    existing_real: set[str] | None = None,
) -> ScanResult:
    """Scan dropped ``paths`` into items (read-only, deterministic, case-insensitive order).

    ``on_batch(items)`` receives the new items every ~0.4 s or 300 items (streaming); a scan that
    ends before its first batch is due never calls it.

    ``existing_real``: real paths already known (no ``realpath`` call on them, unlike ``existing``).

    ``folder_behavior`` ("itself", "contents" or "both") overrides the configured one.
    ``on_path(path, is_dir)`` is called for every entry visited (not filtered, not skipped).
    """
    return _Scanner(settings, mode, existing, cancel, progress, allow_exceed_limit,
                    folder_behavior, on_path, on_batch, existing_real).run(list(paths))


def _blake2b(path: Path, cancel: threading.Event | None) -> str | None:
    digest = hashlib.blake2b()
    try:
        with open(path, "rb") as fh:
            while chunk := fh.read(_CHUNK):
                if cancel is not None and cancel.is_set():
                    return None
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def find_content_duplicates(
    items: list[MediaItem], *, cancel: threading.Event | None = None
) -> list[list[MediaItem]]:
    """Group identical files (same size, then same BLAKE2b digest). Read-only, report only."""
    by_size: dict[int, list[MediaItem]] = {}
    for item in items:
        if item.is_dir:
            continue
        try:
            st = os.stat(item.source)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_size > 0:
            by_size.setdefault(st.st_size, []).append(item)
    groups: list[list[MediaItem]] = []
    for same_size in by_size.values():
        if len(same_size) < 2:
            continue
        by_hash: dict[str, list[MediaItem]] = {}
        for item in same_size:
            if cancel is not None and cancel.is_set():
                return groups
            digest = _blake2b(item.source, cancel)
            if digest is not None:
                by_hash.setdefault(digest, []).append(item)
        groups.extend(g for g in by_hash.values() if len(g) > 1)
    return groups


def is_filtered_name(name: str, settings: Settings) -> bool:
    """True when the scanner skips an entry of that name (hidden, excluded pattern)."""
    if name.startswith(".") and not settings.scan.include_hidden:
        return True
    return any(fnmatch.fnmatchcase(name, p) for p in settings.scan.exclude_patterns)
