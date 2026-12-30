"""Persistent index of the shortcut folders (``library_index.sqlite``, stdlib sqlite3, no Qt).

For every shortcut the index keeps one snapshot of its tree (relative path, kind, logical size,
mtime, device/inode). It answers three needs: what is new since the last walk, how big every
folder is (disk-usage chart), and a complete listing that is never truncated.

Rules of the walk (read-only): symbolic links are not followed and not counted, hidden entries
(leading dot, which includes ``.cleanname-*``) are skipped, unreadable folders are counted as
errors (their previous entries are kept so they are not reported as removed), hard links are
counted once in the totals. The snapshot of a shortcut is replaced in one transaction, only when
the walk was complete; a cancelled, missing or failed walk changes nothing. The first walk of a
shortcut is a silent baseline: nothing is reported as new.

Thread safety: one SQLite connection per thread (WAL), so the index can be shared between the
indexing thread and the thread that follows the renames done by CleanName.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from cleanname.core import fastwalk, volumes
from cleanname.core.config import app_support_dir

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
BATCH_SIZE = 5000
STATUS_COMPLETE = "complete"
STATUS_MISSING = "missing"  # root folder absent (unmounted volume, deleted folder)
STATUS_CANCELLED = "cancelled"
STATUS_ERROR = "error"  # root present but unreadable
_MAX_ATTEMPTS = 3  # walks restarted when CleanName renamed something under the shortcut meanwhile
WALK_WORKERS = 8  # folders listed at once under /Volumes (latency-bound: about 4x on SMB), see core/fastwalk.py
LOCAL_WALK_WORKERS = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(
    shortcut TEXT NOT NULL, relpath TEXT NOT NULL, is_dir INTEGER NOT NULL, size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL, dev INTEGER NOT NULL, ino INTEGER NOT NULL,
    PRIMARY KEY(shortcut, relpath)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS entries_dev_ino ON entries(shortcut, dev, ino);
CREATE TABLE IF NOT EXISTS scans(
    shortcut TEXT PRIMARY KEY, scanned_at TEXT NOT NULL, entries INTEGER NOT NULL,
    total_size INTEGER NOT NULL, errors INTEGER NOT NULL, complete INTEGER NOT NULL);
"""


def default_index_path() -> Path:
    return app_support_dir() / "library_index.sqlite"


@dataclass(slots=True)
class IndexDiff:
    """Changes between two snapshots of one shortcut (relative paths)."""

    new_dirs: list[str] = field(default_factory=list)
    new_files: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    baseline: bool = False  # first walk: silent, nothing is reported as new

    @property
    def empty(self) -> bool:
        return not (self.new_dirs or self.new_files or self.removed)


@dataclass(slots=True)
class IndexResult:
    shortcut: str
    status: str = STATUS_COMPLETE
    entries: int = 0
    total_size: int = 0
    errors: int = 0
    seconds: float = 0.0
    diff: IndexDiff | None = None

    @property
    def complete(self) -> bool:
        return self.status == STATUS_COMPLETE

    @property
    def missing(self) -> bool:
        return self.status == STATUS_MISSING

    @property
    def cancelled(self) -> bool:
        return self.status == STATUS_CANCELLED


@dataclass(slots=True)
class IndexSummary:
    shortcut: str
    scanned_at: str
    entries: int
    total_size: int
    errors: int
    complete: bool

    def scanned_datetime(self) -> datetime | None:
        try:
            return datetime.fromisoformat(self.scanned_at)
        except ValueError:
            return None


@dataclass(slots=True)
class SizeNode:
    name: str
    relpath: str
    size: int
    is_dir: bool
    children: list[SizeNode] = field(default_factory=list)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _relative(path: Path | str, base: Path | str) -> str | None:
    """``path`` relative to ``base`` ("" when equal); None when it is not under ``base``."""
    try:
        rel = Path(path).relative_to(base)
    except ValueError:
        return None
    return "" if str(rel) == "." else str(rel)


def _hidden(rel: str) -> bool:
    return any(part.startswith(".") for part in rel.split("/") if part)


def _prefix_clause(rel: str) -> tuple[str, tuple[str, ...]]:
    """SQL range selecting the strict descendants of ``rel`` (uses the primary key)."""
    if not rel:
        return "", ()
    return " AND relpath > ? AND relpath < ?", (rel + "/", rel + "0")  # '0' is '/' + 1


def _subtree(rel: str) -> tuple[str, tuple[str, ...]]:
    """SQL condition on ``relpath`` selecting ``rel`` itself and all its descendants."""
    return "(relpath = ? OR (relpath > ? AND relpath < ?))", (rel, rel + "/", rel + "0")


class FolderIndex:
    """SQLite snapshot of the shortcut trees (see the module docstring)."""

    def __init__(self, path: Path | str | None = None, *, skip: frozenset[str] = frozenset()) -> None:
        self.skip = skip  # folder names never entered nor counted (besides the hidden ones)
        self._explicit = Path(path) if path is not None else None
        self._local = threading.local()
        self._lock = threading.Lock()
        self._connections: list[sqlite3.Connection] = []
        self._initialised = False
        self._epochs: dict[str, int] = {}  # bumped when a shortcut snapshot is edited by remap/forget
        self._diffs: dict[str, IndexDiff] = {}

    @property
    def path(self) -> Path:
        return self._explicit or default_index_path()

    # -- connections --------------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = self._open(path)
        except sqlite3.DatabaseError:  # not a database (corrupt cache): start again from nothing
            log.warning("Library index %s is unreadable: recreating it", path)
            self.close()
            for suffix in ("", "-wal", "-shm"):
                Path(str(path) + suffix).unlink(missing_ok=True)
            conn = self._open(path)
        self._local.conn = conn
        with self._lock:
            self._connections.append(conn)
        return conn

    def _open(self, path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path, timeout=60, isolation_level=None, check_same_thread=False)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=60000")
            with self._lock:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != SCHEMA_VERSION:
                    if version:  # another schema: the index is only a cache, rebuild it
                        conn.executescript("DROP TABLE IF EXISTS entries; DROP TABLE IF EXISTS scans;")
                    conn.executescript(_SCHEMA)
                    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                else:
                    conn.executescript(_SCHEMA)
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def close(self) -> None:
        """Close every connection (idempotent); the index reopens lazily when used again."""
        with self._lock:
            conns, self._connections = self._connections, []
        for conn in conns:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    def _bump(self, shortcuts: Iterable[str]) -> None:
        with self._lock:
            for s in shortcuts:
                self._epochs[s] = self._epochs.get(s, 0) + 1

    def _epoch(self, shortcut: str) -> int:
        with self._lock:
            return self._epochs.get(shortcut, 0)

    # -- walk ----------------------------------------------------------------------------------
    def index_shortcut(
        self, shortcut: str | Path, *, cancel: threading.Event | None = None,
        progress: Callable[[int, str], None] | None = None,
    ) -> IndexResult:
        """Walk ``shortcut`` and replace its snapshot when the walk is complete.

        ``progress(entries, current_path)`` is called for every entry (the caller throttles).
        """
        key = str(shortcut)
        started = time.monotonic()
        result = IndexResult(shortcut=key)
        for attempt in range(_MAX_ATTEMPTS):
            epoch = self._epoch(key)
            result = self._walk_and_commit(key, epoch, cancel, progress,
                                           last=attempt == _MAX_ATTEMPTS - 1)
            if result.status != "retry":
                break
        result.seconds = time.monotonic() - started
        if result.diff is not None:
            with self._lock:
                self._diffs[key] = result.diff
        return result

    def _walk_and_commit(self, key: str, epoch: int, cancel, progress, *, last: bool) -> IndexResult:
        root = Path(key)
        result = IndexResult(shortcut=key)
        try:
            os.stat(root)
            if not root.is_dir():
                raise NotADirectoryError(key)
            if not volumes.is_available(root):  # e.g. an empty mountpoint left by an unmounted NAS
                raise FileNotFoundError(key)
        except (FileNotFoundError, NotADirectoryError):
            result.status = STATUS_MISSING
            return result
        except OSError:
            result.status = STATUS_ERROR
            result.errors = 1
            return result

        conn = self._connect()
        conn.execute("DROP TABLE IF EXISTS temp.staging")
        conn.execute("CREATE TEMP TABLE staging(relpath TEXT PRIMARY KEY, is_dir INTEGER NOT NULL, "
                     "size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, dev INTEGER NOT NULL, "
                     "ino INTEGER NOT NULL) WITHOUT ROWID")
        try:
            walked = self._walk(root, conn, cancel, progress, self.skip)
            if walked is None:
                result.status = STATUS_CANCELLED
                return result
            _count, errors, unreadable, root_failed = walked
            if root_failed:
                result.status = STATUS_ERROR
                result.errors = errors
                return result
            result.errors = errors
            return self._commit(conn, key, epoch, result, unreadable, last)
        finally:
            try:
                conn.execute("DROP TABLE IF EXISTS temp.staging")
            except sqlite3.Error:
                pass

    @staticmethod
    def _walk(root: Path, conn: sqlite3.Connection, cancel, progress, skip: frozenset[str] = frozenset()):
        """Stream the tree into ``temp.staging``; None when cancelled."""
        insert = "INSERT OR REPLACE INTO temp.staging VALUES (?,?,?,?,?,?)"
        batch: list[tuple] = []
        unreadable: list[str] = []
        count = errors = 0
        top = str(root)
        root_failed = False
        workers = WALK_WORKERS if volumes.volume_root(top) is not None else LOCAL_WALK_WORKERS
        # Folders are listed concurrently with their attributes (no stat per entry): the latency of a network
        # volume overlaps instead of adding up. Hidden folders (and .cleanname-*) are never entered.
        listings = fastwalk.walk(top, workers=workers, cancel=cancel, descend=lambda e: not e.name.startswith(".") and e.name not in skip)
        with closing(listings):
            for folder, listing in listings:
                if cancel is not None and cancel.is_set():
                    return None
                rel_folder = folder[len(top):].lstrip("/")
                if isinstance(listing, OSError):
                    errors += 1
                    if rel_folder:
                        unreadable.append(rel_folder)
                    else:
                        root_failed = True
                    continue
                for entry in listing:
                    if cancel is not None and cancel.is_set():
                        return None
                    name = entry.name
                    if name.startswith(".") or name in skip or entry.is_symlink:  # hidden and .cleanname-*; links are not followed
                        continue
                    if entry.mtime_ns is None or entry.dev is None or entry.ino is None:  # unreadable entry
                        errors += 1
                        continue
                    rel = f"{rel_folder}/{name}" if rel_folder else name
                    batch.append((rel, int(entry.is_dir), 0 if entry.is_dir else entry.size or 0,
                                  entry.mtime_ns, entry.dev, entry.ino))
                    count += 1
                    if progress is not None:
                        progress(count, entry.path)
                    if len(batch) >= BATCH_SIZE:
                        conn.executemany(insert, batch)
                        batch.clear()
        if cancel is not None and cancel.is_set():  # the walk ends quietly when cancelled: it is not a complete one
            return None
        if batch:
            conn.executemany(insert, batch)
        return count, errors, unreadable, root_failed

    def _commit(self, conn, key: str, epoch: int, result: IndexResult, unreadable: list[str],
                last: bool) -> IndexResult:
        conn.execute("BEGIN IMMEDIATE")
        try:
            stale = self._epoch(key) != epoch
            if stale and not last:
                conn.execute("ROLLBACK")
                result.status = "retry"
                return result
            for rel in unreadable:  # keep what was known below a folder that could not be listed
                clause, args = _prefix_clause(rel)
                conn.execute(
                    "INSERT OR IGNORE INTO temp.staging SELECT relpath, is_dir, size, mtime_ns, dev, ino "
                    f"FROM main.entries WHERE shortcut=?{clause}", (key, *args))
            previous = conn.execute("SELECT 1 FROM scans WHERE shortcut=?", (key,)).fetchone()
            if previous is not None and not conn.execute("SELECT 1 FROM temp.staging LIMIT 1").fetchone() \
                    and conn.execute("SELECT 1 FROM main.entries WHERE shortcut=? LIMIT 1", (key,)).fetchone():
                # nothing found where there was content: a stale or empty mountpoint, not a wipe
                conn.execute("ROLLBACK")
                result.status = STATUS_MISSING
                return result
            diff = IndexDiff(baseline=previous is None)
            if previous is not None and not stale:
                for rel, is_dir in conn.execute(
                        "SELECT s.relpath, s.is_dir FROM temp.staging s LEFT JOIN main.entries e "
                        "ON e.shortcut=? AND e.relpath=s.relpath WHERE e.relpath IS NULL "
                        "ORDER BY s.relpath", (key,)):
                    (diff.new_dirs if is_dir else diff.new_files).append(rel)
            if previous is not None:
                diff.removed = [r[0] for r in conn.execute(
                    "SELECT e.relpath FROM main.entries e LEFT JOIN temp.staging s ON s.relpath=e.relpath "
                    "WHERE e.shortcut=? AND s.relpath IS NULL ORDER BY e.relpath", (key,))]
            conn.execute("DELETE FROM main.entries WHERE shortcut=?", (key,))
            conn.execute("INSERT INTO main.entries SELECT ?, relpath, is_dir, size, mtime_ns, dev, ino "
                         "FROM temp.staging", (key,))
            count = conn.execute("SELECT COUNT(*) FROM temp.staging").fetchone()[0]
            total = self._total_size(conn, key)
            conn.execute("INSERT OR REPLACE INTO scans VALUES (?,?,?,?,?,1)",
                         (key, _now_iso(), count, total, result.errors))
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        result.status = STATUS_COMPLETE
        result.entries = count
        result.total_size = total
        result.diff = diff
        return result

    @staticmethod
    def _total_size(conn, key: str) -> int:
        """Sum of the file sizes, each hard-linked inode counted once."""
        total = conn.execute(
            "SELECT COALESCE(SUM(size), 0) FROM main.entries WHERE shortcut=? AND is_dir=0", (key,)
        ).fetchone()[0]
        extra = conn.execute(
            "SELECT COALESCE(SUM(size * (n - 1)), 0) FROM (SELECT size, COUNT(*) AS n FROM main.entries "
            "WHERE shortcut=? AND is_dir=0 GROUP BY dev, ino HAVING n > 1)", (key,)).fetchone()[0]
        return int(total - extra)

    # -- queries -------------------------------------------------------------------------------
    def last_diff(self, shortcut: str | Path) -> IndexDiff | None:
        with self._lock:
            return self._diffs.get(str(shortcut))

    def summary(self, shortcut: str | Path) -> IndexSummary | None:
        row = self._connect().execute(
            "SELECT scanned_at, entries, total_size, errors, complete FROM scans WHERE shortcut=?",
            (str(shortcut),)).fetchone()
        if row is None:
            return None
        return IndexSummary(str(shortcut), row[0], row[1], row[2], row[3], bool(row[4]))

    def shortcuts(self) -> list[str]:
        return [r[0] for r in self._connect().execute("SELECT shortcut FROM scans ORDER BY shortcut")]

    def entry_count(self, shortcut: str | Path) -> int:
        return self._connect().execute(
            "SELECT COUNT(*) FROM entries WHERE shortcut=?", (str(shortcut),)).fetchone()[0]

    def relpaths(self, shortcut: str | Path) -> set[str]:
        return {r[0] for r in self._connect().execute(
            "SELECT relpath FROM entries WHERE shortcut=?", (str(shortcut),))}

    def entries(self, shortcut: str | Path) -> dict[str, tuple[bool, int, int]]:
        """relpath -> (is_dir, size, mtime_ns) of the last complete snapshot."""
        return {r[0]: (bool(r[1]), r[2], r[3]) for r in self._connect().execute(
            "SELECT relpath, is_dir, size, mtime_ns FROM entries WHERE shortcut=?", (str(shortcut),))}

    def entries_for(self, shortcut: str | Path, relpaths: Iterable[str]) -> dict[str, tuple[bool, int, int]]:
        """Like :meth:`entries`, but only for ``relpaths`` (indexed lookups, not the whole shortcut)."""
        wanted = list(dict.fromkeys(relpaths))
        out: dict[str, tuple[bool, int, int]] = {}
        conn = self._connect()
        for start in range(0, len(wanted), 500):
            chunk = wanted[start:start + 500]
            marks = ",".join("?" * len(chunk))
            for r in conn.execute(
                    f"SELECT relpath, is_dir, size, mtime_ns FROM entries WHERE shortcut=? AND relpath IN ({marks})",
                    (str(shortcut), *chunk)):
                out[r[0]] = (bool(r[1]), r[2], r[3])
        return out

    def tree_sizes(self, shortcut: str | Path, rel: str = "", depth: int = 4) -> SizeNode:
        """Aggregated sizes under ``rel`` down to ``depth`` levels (deeper sizes fold into their
        ancestor at that depth); children are sorted by decreasing size, then name."""
        key = str(shortcut)
        rel = rel.strip("/")
        conn = self._connect()
        name = rel.rsplit("/", 1)[-1] if rel else (Path(key).name or key)
        if rel:
            row = conn.execute("SELECT is_dir, size FROM entries WHERE shortcut=? AND relpath=?",
                               (key, rel)).fetchone()
            if row is not None and not row[0]:
                return SizeNode(name, rel, row[1], False)
        clause, args = _prefix_clause(rel)
        cut = len(rel) + 1 if rel else 0
        nodes: dict[str, SizeNode] = {}
        root = SizeNode(name, rel, 0, True)
        depth = max(depth, 0)
        for relpath, is_dir, size in conn.execute(
                f"SELECT relpath, is_dir, size FROM entries WHERE shortcut=?{clause}", (key, *args)):
            parts = relpath[cut:].split("/")
            size = 0 if is_dir else size
            root.size += size
            parent = root
            for level in range(1, min(len(parts), depth) + 1):
                sub = "/".join(parts[:level])
                node = nodes.get(sub)
                if node is None:
                    node = SizeNode(parts[level - 1], f"{rel}/{sub}" if rel else sub, 0,
                                    level < len(parts) or bool(is_dir))
                    nodes[sub] = node
                    parent.children.append(node)
                elif level < len(parts):
                    node.is_dir = True
                node.size += size
                parent = node
        for node in (root, *nodes.values()):
            node.children.sort(key=lambda n: (-n.size, n.name.casefold(), n.name))
        return root

    # -- following the renames done by CleanName ----------------------------------------------
    def remap(self, old_path: Path | str, new_path: Path | str) -> None:
        self.remap_many([(old_path, new_path)])

    def remap_many(self, moves: Iterable[tuple[Path | str, Path | str]]) -> None:
        """Apply, in order, renames/moves done on disk so they are not reported as new later.

        An item moved under a shortcut keeps its place in the snapshot (descendants included); one
        moved out of it (or into a hidden folder) leaves it; a shortcut folder itself that moves
        gets its snapshot re-keyed.
        """
        moves = [(Path(o), Path(n)) for o, n in moves]
        if not moves:
            return
        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            shortcuts = [r[0] for r in conn.execute("SELECT shortcut FROM scans")]
            touched: set[str] = set()
            for old, new in moves:
                for i, shortcut in enumerate(shortcuts):
                    base = Path(shortcut)
                    moved = _relative(base, old)
                    if moved is not None:  # the shortcut folder (or an ancestor) moved
                        target = str(new / moved) if moved else str(new)
                        if target != shortcut:
                            self._rekey(conn, shortcut, target)
                            touched.update((shortcut, target))
                            shortcuts[i] = target
                        continue
                    rel_old = _relative(old, base)
                    if rel_old:
                        rel_new = _relative(new, base)
                        self._move_entries(conn, shortcut, rel_old, rel_new)
                        touched.add(shortcut)
            self._bump(touched)
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def _rekey(self, conn, old: str, new: str) -> None:
        conn.execute("DELETE FROM entries WHERE shortcut=?", (new,))
        conn.execute("DELETE FROM scans WHERE shortcut=?", (new,))
        conn.execute("UPDATE entries SET shortcut=? WHERE shortcut=?", (new, old))
        conn.execute("UPDATE scans SET shortcut=? WHERE shortcut=?", (new, old))
        with self._lock:
            if old in self._diffs:
                self._diffs[new] = self._diffs.pop(old)

    @staticmethod
    def _move_entries(conn, shortcut: str, rel_old: str, rel_new: str | None) -> None:
        old_sql, old_args = _subtree(rel_old)
        known = conn.execute(f"SELECT 1 FROM entries WHERE shortcut=? AND {old_sql} LIMIT 1",
                             (shortcut, *old_args)).fetchone()
        if known is None:
            return  # unknown to the index (never walked): the next walk decides
        rows = conn.execute(
            f"SELECT relpath, is_dir, size, mtime_ns, dev, ino FROM entries WHERE shortcut=? AND {old_sql}",
            (shortcut, *old_args)).fetchall()
        conn.execute(f"DELETE FROM entries WHERE shortcut=? AND {old_sql}", (shortcut, *old_args))
        if not rel_new or _hidden(rel_new):  # left the shortcut, or became hidden (e.g. quarantine)
            return
        new_sql, new_args = _subtree(rel_new)
        conn.execute(f"DELETE FROM entries WHERE shortcut=? AND {new_sql}", (shortcut, *new_args))
        conn.executemany("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?,?)",
                         [(shortcut, rel_new + r[0][len(rel_old):], *r[1:]) for r in rows])
        # folders created on the way (organize) are CleanName's own: they are not "new"
        parent = rel_new.rpartition("/")[0]
        while parent:
            if conn.execute("SELECT 1 FROM entries WHERE shortcut=? AND relpath=?",
                            (shortcut, parent)).fetchone():
                break
            conn.execute("INSERT INTO entries VALUES (?,?,1,0,0,0,0)", (shortcut, parent))
            parent = parent.rpartition("/")[0]

    def remap_shortcut(self, old: Path | str, new: Path | str) -> None:
        """A shortcut was renamed or moved: its snapshot follows it (relative paths unchanged)."""
        old_key, new_key = str(old), str(new)
        if old_key == new_key:
            return
        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("SELECT 1 FROM scans WHERE shortcut=?", (old_key,)).fetchone():
                self._rekey(conn, old_key, new_key)
                self._bump((old_key, new_key))
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def forget(self, shortcut: str | Path) -> None:
        """The shortcut was removed: drop its snapshot."""
        key = str(shortcut)
        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM entries WHERE shortcut=?", (key,))
            conn.execute("DELETE FROM scans WHERE shortcut=?", (key,))
            self._bump((key,))
            conn.execute("COMMIT")
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        with self._lock:
            self._diffs.pop(key, None)
