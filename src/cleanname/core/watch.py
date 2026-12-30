"""Watched folders: new entries that are certainly safe are organised automatically, the rest waits.

An *entry* is one top-level file or folder of a watched folder (a loose video takes its loose
sidecars with it). Priority: never lose, overwrite or process an incomplete file. State lives in
``watch.sqlite``, shared by the GUI, the command line and the single worker (``watch.lock``).
"""

from __future__ import annotations

import copy
import fnmatch
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from cleanname.core import cleanup, executor, fsops
from cleanname.core.config import LibraryRoots, Settings, app_support_dir
from cleanname.core.film_collections import REVIEW_PREFIX
from cleanname.core.formatting import SEASON_DIR_RE
from cleanname.core.history import KIND_UNDO, HistoryStore
from cleanname.core.library import is_collection_name
from cleanname.core.models import (
    FileRole,
    ItemStatus,
    MediaType,
    Mode,
    Operation,
    OperationPlan,
    OpState,
    OpType,
)
from cleanname.core.naming_format import apply_preset
from cleanname.core.pipeline import PlanResult, make_plan
from cleanname.core.planner import build_plan

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

log = logging.getLogger(__name__)

SETTLING, QUEUED, PROCESSING = "settling", "queued", "processing"
HELD, DONE, FAILED, QUARANTINED = "held", "done", "failed", "quarantined"
_FINAL = (HELD, DONE, FAILED, QUARANTINED)
#: held/failed rows that stay as they are, whatever the content becomes, until Retry
_STICKY = ("interrupted", "rollback")

#: ``auto``: films and series together, named with the current settings
TYPES = ("auto", "film", "serie", "musique", "application")
SUPPORTED_TYPES = ("auto", "film", "serie")
COLLECTION_MODES = ("off", "sequels", "distributor")
FAILED_DIR_NAME = ".cleanname-failed"
MIN_INTERVAL, MIN_GRACE = 1.0, 5.0  # floors of the settings (tests lower them)
LSOF_MAX_FILES, LSOF_TIMEOUT = 500, 10.0
MAX_EVENTS, MAX_SEEN = 3000, 20000
#: added to ``cleanup.partial_markers`` (whose value may be an older one, saved in the settings)
PARTIAL_SUFFIXES = (".download", ".!ut", ".bc!", ".aria2", ".filepart", ".opdownload", ".td")
_TV_TYPES = (MediaType.EPISODE, MediaType.SEASON_PACK)


class WatcherBusy(RuntimeError):
    """Another process (or thread) already runs the watcher."""


class WatchError(ValueError):
    """A Retry / Accept that cannot be honoured."""


@dataclass(slots=True)
class WatchFolder:
    path: Path
    type: str
    destination: Path | None = None
    collections: str = "off"
    preset: str = ""
    enabled: bool = True

    @property
    def supported(self) -> bool:
        return self.type in SUPPORTED_TYPES


# -- configuration --------------------------------------------------------------------------------

def _norm(path: Path | str) -> str:
    return unicodedata.normalize("NFC", os.path.realpath(path)).casefold()


def _inside(a: str, b: str) -> bool:
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def _refusal(path: Path, *, volume_ok: bool = False) -> str:
    if path.is_symlink():
        return "is a symbolic link"
    real = os.path.realpath(path)
    if cleanup._system_refusal(real):
        return "is a system folder, the home folder or one of its parents"
    if not volume_ok and executor._is_volume_root(real):
        return "is the root of a volume"
    if os.path.exists(path) and not os.path.isdir(path):
        return "is not a folder"
    return ""


def parse_folders(settings: Settings) -> tuple[list[WatchFolder], list[str]]:
    """Valid folders and the reasons the other entries are ignored (they stay in the file).

    A missing folder is valid: it is offline."""
    folders: list[WatchFolder] = []
    errors: list[str] = []
    for index, raw in enumerate(settings.watch.folders, start=1):
        where = f"watched folder {index}"
        if not isinstance(raw, dict):
            errors.append(f"{where}: not an object")
            continue
        values = {k: raw.get(k) or "" for k in ("path", "type", "destination", "collections", "preset")}
        if not all(isinstance(v, str) for v in values.values()):
            errors.append(f"{where}: values must be text")
            continue
        text, kind, dest = values["path"], values["type"], values["destination"]
        where = f"{where} ({text or 'no path'})"
        problem = ""
        collections = values["collections"] or "off"
        enabled = raw.get("enabled", True)
        if not text or not Path(text).is_absolute():
            problem = "the path must be absolute"
        elif kind not in TYPES:
            problem = f"unknown type {kind!r}"
        elif kind == "auto" and dest:
            problem = "a folder of type 'auto' is organised in place: remove the destination"
        elif collections not in COLLECTION_MODES:
            problem = f"unknown collections mode {collections!r}"
        elif not isinstance(enabled, bool):
            problem = "'enabled' must be true or false"
        elif reason := _refusal(Path(text)):
            problem = f"the folder {reason}"
        elif dest and not Path(dest).is_absolute():
            problem = "the destination must be absolute"
        elif dest and (reason := _refusal(Path(dest), volume_ok=True)):
            problem = f"the destination {reason}"
        elif values["preset"]:
            try:
                apply_preset(copy.deepcopy(settings), values["preset"])
            except KeyError:
                problem = f"unknown preset {values['preset']!r}"
        if problem:
            errors.append(f"{where}: {problem}")
            continue
        folders.append(WatchFolder(Path(text), kind, Path(dest) if dest else None,
                                   collections if kind in ("auto", "film") else "off", values["preset"], enabled))
    bad: dict[int, str] = {}
    active = [(i, f) for i, f in enumerate(folders) if f.enabled]
    for i, one in active:
        for j, other in active:
            a, b = _norm(one.path), _norm(other.path)
            if i != j and (_inside(a, b) or _inside(b, a)):
                bad[i] = f"overlaps the watched folder {other.path}"
            if one.destination is not None:
                d = _norm(one.destination)
                if _inside(d, b) or _inside(b, d):
                    bad[i] = f"its destination overlaps the watched folder {other.path}"
    errors.extend(f"{folders[i].path}: {reason}" for i, reason in bad.items())
    return [f for i, f in enumerate(folders) if i not in bad], errors


def _online(path: Path) -> bool:
    """An existing folder; under /Volumes its volume must be mounted (a leftover folder is not)."""
    if not os.path.isdir(path):
        return False
    parts = Path(os.path.realpath(path)).parts
    if len(parts) > 2 and parts[1] == "Volumes":
        return os.path.ismount(os.path.join(*parts[:3]))
    return True


# -- entries --------------------------------------------------------------------------------------

def _excluded(name: str, settings: Settings) -> bool:
    return name == ".DS_Store" or any(fnmatch.fnmatchcase(name, p) for p in settings.scan.exclude_patterns)


def _is_partial(name: str, settings: Settings) -> bool:
    low = name.casefold()
    markers = [*settings.cleanup.partial_markers, *PARTIAL_SUFFIXES]
    return name.startswith(fsops.PARTIAL_PREFIX) or any(low.endswith(m.casefold()) for m in markers if m)


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lstrip(".").casefold()


def list_entries(folder: Path, settings: Settings) -> tuple[dict[Path, list[Path]], list[str]]:
    """``{entry: [paths]}`` of the top level of ``folder``, and the partial-download names found there."""
    files: list[str] = []
    dirs: list[str] = []
    partial: list[str] = []
    with os.scandir(folder) as it:
        for e in it:
            if _is_partial(e.name, settings):
                partial.append(e.name)
            if (e.name.startswith(".") or e.is_symlink() or _excluded(e.name, settings)
                    or e.name == settings.cleanup.quarantine_dir_name):
                continue
            (dirs if e.is_dir(follow_symlinks=False) else files).append(e.name)
    videos = {e.casefold() for e in settings.extensions.video}
    ext = settings.extensions
    side = {e.casefold() for e in (*ext.subtitle, *ext.metadata, *ext.image)}
    groups = {folder / n: [folder / n] for n in sorted(files + dirs)}
    mains = sorted((n for n in files if _ext(n) in videos), key=len, reverse=True)
    for name in sorted(files):
        if _ext(name) not in side:
            continue
        low = name.casefold()
        for video in mains:
            stem = os.path.splitext(video)[0].casefold()
            if low.startswith((stem + ".", stem + "-")):
                groups[folder / video].extend(groups.pop(folder / name))
                break
    return groups, partial


@dataclass(slots=True)
class Snapshot:
    signature: str
    files: list[tuple[str, int, int]] = field(default_factory=list)  # path, size, mtime_ns
    partial: str = ""
    depth: int = 0


def snapshot(paths: list[Path], settings: Settings) -> Snapshot:
    """Fingerprint of the regular files of an entry (links never followed); OSError when unreadable."""
    root = paths[0].parent
    found = Snapshot("")

    def walk(path: Path, st: os.stat_result, depth: int) -> None:
        if stat.S_ISREG(st.st_mode):
            found.files.append((str(path), st.st_size, st.st_mtime_ns))
            found.depth = max(found.depth, depth)
        elif stat.S_ISDIR(st.st_mode):
            with os.scandir(path) as it:
                for e in it:
                    if _is_partial(e.name, settings):
                        found.partial = found.partial or e.name
                    if not _excluded(e.name, settings):
                        walk(Path(e.path), e.stat(follow_symlinks=False), depth + 1)

    for path in paths:
        if _is_partial(path.name, settings):
            found.partial = found.partial or path.name
        walk(path, os.lstat(path), 0)
    found.files.sort()
    lines = [[os.path.relpath(p, root), size, mtime] for p, size, mtime in found.files]
    found.signature = hashlib.sha256(json.dumps(lines).encode()).hexdigest()
    return found


def open_for_write(files: list[tuple[str, int, int]]) -> bool:
    """True when ``lsof`` reports a writer on one of the most recent files. Unknown (no lsof,
    timeout): False, the other stability criteria decide."""
    lsof = shutil.which("lsof") or ("/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else None)
    if lsof is None or not files:
        return False
    # shortcut: only the newest files are asked about; raise LSOF_MAX_FILES for huge packs
    newest = [p for p, _, _ in sorted(files, key=lambda f: -f[2])[:LSOF_MAX_FILES]]
    try:
        result = subprocess.run([lsof, "-F", "pa", "--", *newest], capture_output=True, text=True,
                                errors="replace", timeout=LSOF_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode < 0:  # interrupted by a signal: no answer, try again later
        return True
    return any(line in ("aw", "au") for line in result.stdout.splitlines())


def _unstable(snap: Snapshot, entry: Path, partial: list[str], settings: Settings) -> str:
    """Why this content cannot be touched yet ("" when it can)."""
    if snap.partial:
        return f"partial download: {snap.partial}"
    stem = (entry.name if entry.is_dir() else entry.stem).casefold() + "."
    for name in partial:
        if name.casefold().startswith(stem):
            return f"partial download: {name}"
    videos = {e.casefold() for e in settings.extensions.video}
    if not sum(size for _, size, _ in snap.files) or any(
            not size and _ext(p) in videos for p, size, _ in snap.files):
        return "empty"
    if open_for_write(snap.files):
        return "a file is being written"
    return ""


# -- storage --------------------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(
    path TEXT PRIMARY KEY, id TEXT NOT NULL, folder TEXT NOT NULL, signature TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL, since REAL NOT NULL DEFAULT 0, seen INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', batch_id TEXT NOT NULL DEFAULT '',
    accept INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS seen(
    path TEXT NOT NULL, signature TEXT NOT NULL, state TEXT NOT NULL, message TEXT NOT NULL,
    batch_id TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(path, signature));
CREATE TABLE IF NOT EXISTS events(n INTEGER PRIMARY KEY, at REAL, level TEXT, path TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def db_path() -> Path:
    return app_support_dir() / "watch.sqlite"


def _connect(path: str | Path) -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.executescript(_SCHEMA)
    return con


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    with closing(_connect(db_path())) as con:
        yield con


def set_paused(paused: bool) -> None:
    with _db() as con:
        con.execute("INSERT OR REPLACE INTO meta VALUES('paused', ?)", ("1" if paused else "0",))


def _paused(con: sqlite3.Connection) -> bool:
    row = con.execute("SELECT value FROM meta WHERE key='paused'").fetchone()
    return bool(row) and row[0] == "1"


def is_paused() -> bool:
    if not db_path().exists():
        return False
    with _db() as con:
        return _paused(con)


def entries(limit: int = 500) -> list[dict]:
    """Most recently updated entries first."""
    if not db_path().exists():
        return []
    with _db() as con:
        return [dict(r) for r in con.execute(
            "SELECT * FROM entries ORDER BY updated DESC, path LIMIT ?", (limit,))]


def events(limit: int = 100) -> list[dict]:
    """The last ``limit`` events, oldest first."""
    if not db_path().exists():
        return []
    with _db() as con:
        rows = con.execute("SELECT at, level, path, message FROM events ORDER BY n DESC LIMIT ?",
                           (max(0, limit),)).fetchall()
    return [dict(r) for r in reversed(rows)]


def _requeue(ident: str, *, accept: bool) -> None:
    with _db() as con:
        row = con.execute("SELECT * FROM entries WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise WatchError(f"unknown entry: {ident}")
        if row["state"] == PROCESSING:
            raise WatchError("this entry is being processed")
        if accept and row["state"] != HELD:
            raise WatchError("only a held entry can be accepted")
        if not os.path.lexists(row["path"]):
            raise WatchError(f"the entry is no longer there: {row['path']}")
        con.execute("DELETE FROM seen WHERE path=?", (row["path"],))
        con.execute(
            "UPDATE entries SET state=?, reason='', message='', attempts=0, next_try=0, seen=0,"
            " accept=?, updated=? WHERE path=?",  # ``since`` stays: it is when this content was first seen
            (SETTLING, int(accept), time.time(), row["path"]))


def retry(ident: str) -> None:
    _requeue(ident, accept=False)


def accept(ident: str) -> None:
    """Process a held entry again, accepting what needs review (conflicts and errors still block)."""
    _requeue(ident, accept=True)


# -- the worker -----------------------------------------------------------------------------------

@dataclass(slots=True)
class _Verdict:
    action: str  # run | done | held
    message: str = ""
    result: PlanResult | None = None


class _Recording:
    """History store that tells the batch id before the first file moves."""

    def __init__(self, store: HistoryStore, on_batch: Callable[[str], None]) -> None:
        self._store, self._on_batch = store, on_batch

    def begin_batch(self, plan: OperationPlan, **kwargs):
        journal = self._store.begin_batch(plan, **kwargs)
        self._on_batch(journal.batch_id)
        return journal


class Watcher:
    """One pass is :meth:`tick`; :meth:`run` repeats it. Use from a single thread."""

    def __init__(self, settings: Settings, history: HistoryStore, *, clock: Callable[[], float] = time.time,
                 dry_run: bool = False, on_event: Callable[[str, str, str], None] | None = None) -> None:
        self.settings = settings
        self.history = history
        self.clock = clock
        self.dry_run = dry_run
        self.on_event = on_event
        self.busy = threading.Event()  # set while files move
        cfg = settings.watch
        self.interval = max(MIN_INTERVAL, cfg.interval_seconds)
        self.grace = max(MIN_GRACE, cfg.grace_seconds)
        self.max_queue = max(1, cfg.max_queue)
        self.max_attempts = max(1, cfg.max_attempts)
        self._con: sqlite3.Connection | None = None
        self._lock = None
        self._once: set[str] = set()

    # -- plumbing ---------------------------------------------------------------------------
    def open(self) -> None:
        """Take the single-worker lock and the database (idempotent); raises WatcherBusy."""
        if self._con is not None:
            return
        if self.dry_run:  # nothing is written: state lives in memory
            self._con = _connect(":memory:")
            return
        path = app_support_dir() / "watch.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = open(path, "a")  # noqa: SIM115 - held until close()
        if fcntl is not None:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                lock.close()
                raise WatcherBusy("the watcher is already running in another process") from None
        self._lock = lock
        self._con = _connect(db_path())
        self._recover()

    def close(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    def event(self, level: str, path: Path | str, message: str) -> None:
        log.log(logging.getLevelName(level.upper()), "%s: %s", path, message)
        assert self._con is not None
        cur = self._con.execute("INSERT INTO events(at, level, path, message) VALUES(?,?,?,?)",
                                (self.clock(), level, str(path), message))
        self._con.execute("DELETE FROM events WHERE n <= ?", (cur.lastrowid - MAX_EVENTS,))
        if self.on_event is not None:
            self.on_event(level, str(path), message)

    def _event_once(self, key: str, level: str, path: Path | str, message: str) -> None:
        if key not in self._once:
            self._once.add(key)
            self.event(level, path, message)

    def _row(self, path: Path | str) -> sqlite3.Row | None:
        return self._con.execute("SELECT * FROM entries WHERE path=?", (str(path),)).fetchone()

    def _set(self, folder: Path | str, path: Path | str, **values: object) -> None:
        values["updated"] = self.clock()
        if self._row(path) is None:
            ident = hashlib.sha1(str(path).encode("utf-8", "surrogateescape")).hexdigest()[:10]
            values = {"path": str(path), "id": ident, "folder": str(folder), "state": SETTLING, **values}
            self._con.execute(f"INSERT INTO entries({','.join(values)}) VALUES({','.join('?' * len(values))})",
                              list(values.values()))
        else:
            self._con.execute(f"UPDATE entries SET {','.join(k + '=?' for k in values)} WHERE path=?",
                              [*values.values(), str(path)])

    def _finish(self, folder: Path, path: Path, signature: str, state: str, message: str = "",
                *, reason: str = "", batch_id: str = "") -> None:
        """Record a final state; this content is never processed again without Retry."""
        self._set(folder, path, signature=signature, state=state, message=message, reason=reason,
                  batch_id=batch_id, accept=0, next_try=0)
        self._remember(path, signature, state, message, batch_id)
        level = "info" if state == DONE else "warning" if state == HELD else "error"
        self.event(level, path, f"{state}" + (f": {message}" if message else ""))

    def _remember(self, path: Path, signature: str, state: str, message: str, batch_id: str) -> None:
        self._con.execute("INSERT OR REPLACE INTO seen VALUES(?,?,?,?,?,?)",
                          (str(path), signature, state, message, batch_id, self.clock()))
        self._con.execute("DELETE FROM seen WHERE rowid IN (SELECT rowid FROM seen ORDER BY updated DESC"
                          " LIMIT -1 OFFSET ?)", (MAX_SEEN,))

    def _undone_by_user(self, path: Path) -> str:
        """Batch id of an undone (even partly) batch that touched this path, else ""."""
        ids = {r[0] for r in self._con.execute("SELECT batch_id FROM seen WHERE path=? AND batch_id != ''",
                                               (str(path),))}
        if ids:
            for batch in self.history.list_batches():
                if batch.kind == KIND_UNDO and batch.undo_of in ids:
                    return batch.undo_of
        return ""

    def _recover(self) -> None:
        """A row left ``processing`` means the worker died mid-way: never resumed automatically."""
        for row in self._con.execute("SELECT * FROM entries WHERE state=?", (PROCESSING,)).fetchall():
            folder = Path(row["folder"])
            message = "interrupted"
            touched: set[str] = set()
            if row["batch_id"]:
                message = f"interrupted, check batch {row['batch_id'][:8]}"
                try:
                    record = self.history.load_batch(row["batch_id"])
                    paths = [o.target for o in (*record.planned, *record.ops)] + record.dirs_created
                    touched = {p.relative_to(folder).parts[0] for p in paths
                               if p != folder and p.is_relative_to(folder)}
                except (KeyError, OSError) as exc:
                    log.warning("cannot read the interrupted batch: %s", exc)
            self._set(folder, row["path"], state=HELD, reason="interrupted", message=message)
            self.event("error", row["path"], message)
            if not touched or not folder.is_dir():
                continue
            # what the batch already moved must not be picked up as a new entry either
            for key, paths in list_entries(folder, self.settings)[0].items():
                if str(key) != row["path"] and touched & {p.name for p in paths}:
                    self._set(folder, key, state=HELD, reason="interrupted", message=message,
                              signature="", batch_id=row["batch_id"])

    # -- one pass ---------------------------------------------------------------------------
    def tick(self, stop: threading.Event | None = None) -> None:
        self.open()
        if _paused(self._con):
            return
        folders, errors = parse_folders(self.settings)
        for error in errors:
            self._event_once(f"invalid:{error}", "error", "", error)
        listings: dict[Path, tuple[WatchFolder, dict[Path, list[Path]], list[str]]] = {}
        for folder in folders:
            if not folder.enabled:
                continue
            if not folder.supported:
                self._event_once(f"type:{folder.path}", "info", folder.path, f"{folder.type}: not supported yet")
                continue
            offline = f"offline:{folder.path}"
            try:
                if not _online(folder.path):
                    raise FileNotFoundError("folder offline")
                groups, partial = list_entries(folder.path, self.settings)
            except OSError as exc:
                self._event_once(offline, "warning", folder.path, f"offline: {exc}")
                continue
            self._once.discard(offline)
            listings[folder.path] = (folder, groups, partial)
            self._forget_vanished(folder.path, groups)
            for key, paths in groups.items():
                self._observe(folder.path, key, paths, partial)
        for row in self._con.execute("SELECT * FROM entries WHERE state=? ORDER BY since, path",
                                     (QUEUED,)).fetchall():
            if (stop is not None and stop.is_set()) or _paused(self._con):
                return
            found = listings.get(Path(row["folder"]))
            if found is None or Path(row["path"]) not in found[1]:
                continue
            current = self._row(row["path"])
            if current is None or current["state"] != QUEUED:
                continue  # taken by a joint collection run
            self._process(found[0], Path(row["path"]), found[1], found[2], current)

    def _forget_vanished(self, folder: Path, groups: dict[Path, list[Path]]) -> None:
        for row in self._con.execute("SELECT path FROM entries WHERE folder=? AND state IN (?,?)",
                                     (str(folder), SETTLING, QUEUED)).fetchall():
            if Path(row["path"]) not in groups:
                self._con.execute("DELETE FROM entries WHERE path=?", (row["path"],))

    def _observe(self, folder: Path, key: Path, paths: list[Path], partial: list[str]) -> None:
        row = self._row(key)
        if row is not None and row["reason"] in _STICKY:
            return
        try:
            snap = snapshot(paths, self.settings)
        except OSError as exc:
            self._set(folder, key, state=SETTLING, signature="", message=f"cannot read: {exc}")
            return
        now = self.clock()
        if row is None or row["signature"] != snap.signature:
            old = self._con.execute("SELECT * FROM seen WHERE path=? AND signature=?",
                                    (str(key), snap.signature)).fetchone()
            if old is not None:  # already handled (e.g. brought back by an undo): leave it alone
                state = HELD if old["state"] == QUARANTINED else old["state"]
                self._set(folder, key, signature=snap.signature, state=state, message=old["message"],
                          reason="", batch_id=old["batch_id"], accept=0)
                return
            self._set(folder, key, signature=snap.signature, state=SETTLING, since=now, seen=1,
                      attempts=0, next_try=0, message="", reason="", accept=0)
            return
        if row["state"] in _FINAL:
            return
        seen = row["seen"] + 1
        self._set(folder, key, seen=seen)
        if row["state"] != SETTLING or seen < 2 or now - row["since"] < self.grace or now < row["next_try"]:
            return
        problem = _unstable(snap, key, partial, self.settings)
        if problem:
            self._set(folder, key, message=problem)
            return
        if undone := self._undone_by_user(key):
            self._finish(folder, key, snap.signature, HELD,
                         f"you undid batch {undone[:8]}: Retry to process it again")
            return
        count = self._con.execute("SELECT COUNT(*) FROM entries WHERE state=?", (QUEUED,)).fetchone()[0]
        if count >= self.max_queue:
            self._event_once("full", "warning", folder, "queue full: the other entries wait")
            return
        self._once.discard("full")
        self._set(folder, key, state=QUEUED, message="")

    # -- planning ---------------------------------------------------------------------------
    def _settings_for(self, folder: WatchFolder, depth: int) -> Settings:
        s = copy.deepcopy(self.settings)
        preset = folder.preset or ("seasons" if folder.type == "serie" else "")
        if preset:
            apply_preset(s, preset)
        s.collections.mode = folder.collections
        s.scan.max_depth = max(5, depth + 1, s.scan.max_depth)
        s.scan.follow_symlinks = False
        s.scan.folder_drop_behavior = {"plex": "both", "organize": "contents"}
        if folder.destination is not None:
            dest = str(folder.destination)
            s.roots = LibraryRoots(movies=dest) if folder.type == "film" else LibraryRoots(tv=dest)
            s.execution.remove_empty_source_dirs = True
        return s

    def _evaluate(self, folder: WatchFolder, paths: list[Path], settings: Settings, accept_review: bool) -> _Verdict:
        """All or nothing: a plan runs only when every part of it is certain."""
        mode = Mode.PLEX if folder.destination is None else Mode.ORGANIZE
        result = make_plan(paths, settings, mode)
        items = result.scan.items
        if result.scan.limit_exceeded or any(s.reason.startswith("cannot") for s in result.scan.skipped):
            return _Verdict("held", "the entry could not be scanned entirely")
        videos = [i for i in items if i.role is FileRole.VIDEO and not i.is_dir]
        if not videos:
            return _Verdict("done", "nothing to do")
        wrong = {"film": _TV_TYPES, "serie": (MediaType.MOVIE,)}.get(folder.type, ())
        for item in videos:
            if item.media_type in wrong:
                return _Verdict("held", f"{item.source.name}: looks like {item.media_type.value}, "
                                        f"not allowed in a {folder.type} folder")
            if (item.media_type is MediaType.MOVIE and not accept_review
                    and (item.release is None or item.release.year is None)):
                return _Verdict("held", f"{item.source.name}: no year recognised")
        if accept_review:
            for item in items:
                if item.status is ItemStatus.REVIEW and (item.target_path or item.proposed_name):
                    item.included = True
            protected = result.plan.protected_dirs
            result.plan = build_plan(items, mode, settings)
            result.plan.protected_dirs = protected
        problems = []
        for item in items:
            review = item.status is ItemStatus.REVIEW and not accept_review
            if review or item.errors or item.status in (ItemStatus.CONFLICT, ItemStatus.ERROR):
                why = "; ".join([*item.errors, *item.warnings]) or item.status.value
                problems.append(f"{item.source.name}: {why}")
        for op in result.plan.operations:
            if op.is_blocked:
                problems.append(f"{op.source.name}: " + "; ".join(
                    [*op.errors, *(c.message for c in op.conflicts if c.blocking)]))
            elif not op.selected:
                problems.append(f"{op.source.name}: needs a manual choice")
            elif op.op_type is OpType.DELETE or not any(op.source.is_relative_to(p) for p in paths):
                problems.append(f"{op.source.name}: the plan would touch files outside this entry")
        if problems:
            return _Verdict("held", " | ".join(problems[:3]))
        if not result.plan.selected_ops():
            return _Verdict("done", "nothing to do")
        # in place, the watched folder; with a destination, it and the watched folder stay
        result.plan.protected_dirs = [folder.path, *([folder.destination] if folder.destination
                                                     else result.plan.protected_dirs)]
        return _Verdict("run", result=result)

    def _only_collection(self, folder: WatchFolder, paths: list[Path], settings: Settings) -> bool:
        if folder.collections == "off":
            return False
        mode = Mode.PLEX if folder.destination is None else Mode.ORGANIZE
        review = [i for i in make_plan(paths, settings, mode).scan.items if i.status is ItemStatus.REVIEW]
        films = {i.id for i in review if any(w.startswith(REVIEW_PREFIX) for w in i.warnings)}
        if not films or any(i.id not in films and i.parent_id not in films for i in review):
            return False
        off = copy.deepcopy(settings)
        off.collections.mode = "off"
        return self._evaluate(folder, paths, off, False).action == "run"

    def _joint(self, folder: WatchFolder, key: Path, groups: dict[Path, list[Path]], partial: list[str]
               ) -> tuple[_Verdict, dict[Path, Snapshot]] | None:
        """This film planned together with the ones of its collection that are held for it or queued."""
        snaps: dict[Path, Snapshot] = {}
        for row in self._con.execute(
                "SELECT * FROM entries WHERE folder=? AND ((state=? AND reason='collection')"
                " OR (state=? AND accept=0))", (str(folder.path), HELD, QUEUED)).fetchall():
            other = Path(row["path"])
            if other == key or other not in groups:
                continue
            try:
                snap = snapshot(groups[other], self.settings)
            except OSError:
                continue
            if snap.signature == row["signature"] and not _unstable(snap, other, partial, self.settings):
                snaps[other] = snap
        if not snaps:
            return None
        snaps[key] = snapshot(groups[key], self.settings)
        settings = self._settings_for(folder, max(s.depth for s in snaps.values()))
        mode = Mode.PLEX if folder.destination is None else Mode.ORGANIZE
        owner = {p: k for k in snaps for p in groups[k]}
        homes: dict[Path, set[str]] = {}
        for item in make_plan(list(owner), settings, mode).scan.items:
            k = next((owner[p] for p in (item.source, *item.source.parents) if p in owner), None)
            if k is not None and item.target_path is not None:
                homes.setdefault(k, set()).update(
                    p.name for p in item.target_path.parents if is_collection_name(p.name))
        # the others (another saga, still ambiguous) must not block these
        snaps = {k: s for k, s in snaps.items() if homes.get(k, set()) & homes.get(key, set())}
        if len(snaps) < 2:
            return None
        verdict = self._evaluate(folder, [p for k in snaps for p in groups[k]], settings, False)
        return (verdict, snaps) if verdict.action == "run" else None

    # -- processing -------------------------------------------------------------------------
    def _process(self, folder: WatchFolder, key: Path, groups: dict[Path, list[Path]], partial: list[str],
                 row: sqlite3.Row) -> None:
        dest = folder.destination
        if dest is not None and not _online(dest):
            self._set(folder.path, key, message="destination offline")
            self._event_once(f"dest:{dest}", "warning", dest, "destination offline: waiting")
            return
        self._once.discard(f"dest:{dest}")
        try:
            with SEASON_DIR_RE.private():  # the preset of this folder must not leak to the GUI thread
                self._plan_and_run(folder, key, groups, partial, row)
        except Exception as exc:
            log.warning("watch: %s", key, exc_info=True)
            moving = self._con.execute("SELECT * FROM entries WHERE folder=? AND state=?",
                                       (str(folder.path), PROCESSING)).fetchall()
            for r in moving:  # files may have moved: nothing more happens to them without Retry
                self._finish(folder.path, Path(r["path"]), r["signature"], FAILED,
                             f"{exc} (check batch {r['batch_id'][:8]})", reason="rollback", batch_id=r["batch_id"])
            if not moving:
                self._finish(folder.path, key, row["signature"], HELD, f"cannot analyse: {exc}")

    def _plan_and_run(self, folder: WatchFolder, key: Path, groups: dict[Path, list[Path]],
                      partial: list[str], row: sqlite3.Row) -> None:
        paths = groups[key]
        snap = snapshot(paths, self.settings)
        if snap.signature != row["signature"]:
            self._set(folder.path, key, state=SETTLING, signature="")
            return
        settings = self._settings_for(folder, snap.depth)
        verdict = self._evaluate(folder, paths, settings, bool(row["accept"]))
        snaps = {key: snap}
        reason = ""
        if verdict.action == "held" and self._only_collection(folder, paths, settings):
            joint = self._joint(folder, key, groups, partial)
            if joint is not None:
                verdict, snaps = joint
            else:
                reason = "collection"
        elif verdict.action == "run" and folder.collections == "sequels" and not row["accept"]:
            verdict, snaps = self._joint(folder, key, groups, partial) or (verdict, snaps)
        if verdict.action != "run":
            self._finish(folder.path, key, snap.signature, HELD if verdict.action == "held" else DONE,
                         verdict.message, reason=reason)
            return
        plan = verdict.result.plan
        if self.dry_run:
            for op in plan.selected_ops():
                self.event("info", op.source, f"would move to {op.target}")
            for k, s in snaps.items():
                self._finish(folder.path, k, s.signature, DONE, "dry run")
            return
        for k, s in snaps.items():  # last look before the first move
            now = snapshot(groups[k], self.settings)
            if now.signature != s.signature or _unstable(now, k, list_entries(folder.path, self.settings)[1],
                                                         self.settings):
                self._set(folder.path, k, state=SETTLING, signature="")
                return
        if folder.destination is not None and not _online(folder.destination):
            return
        self._run(folder, settings, plan, groups, snaps)

    def _run(self, folder: WatchFolder, settings: Settings, plan: OperationPlan,
             groups: dict[Path, list[Path]], snaps: dict[Path, Snapshot]) -> None:
        before = self._signatures(groups)

        def started(batch_id: str) -> None:
            for k, s in snaps.items():
                self._set(folder.path, k, state=PROCESSING, batch_id=batch_id, signature=s.signature)

        self.busy.set()
        try:
            for k in snaps:  # written before execute: a crash from here on is seen at restart
                self._set(folder.path, k, state=PROCESSING, batch_id="")
            try:
                report = executor.execute(plan, settings, history=_Recording(self.history, started))
            except OSError as exc:
                if str(exc) != executor.LOCK_BUSY:
                    raise
                for k in snaps:  # nothing was touched
                    self._set(folder.path, k, state=QUEUED, message=str(exc))
                return
            summary = report.summary()
            if not (summary["failed"] or summary["skipped"] or report.cancelled):
                self._succeeded(folder, plan, groups, snaps, before, report.batch_id)
            else:
                self._failed(folder, settings, groups, snaps, report)
        finally:
            self.busy.clear()

    def _signatures(self, groups: dict[Path, list[Path]]) -> dict[Path, str]:
        out = {}
        for key, paths in groups.items():
            try:
                out[key] = snapshot(paths, self.settings).signature
            except OSError:
                out[key] = ""
        return out

    def _succeeded(self, folder: WatchFolder, plan: OperationPlan, groups: dict[Path, list[Path]],
                   snaps: dict[Path, Snapshot], before: dict[Path, str], batch_id: str) -> None:
        for key, snap in snaps.items():
            self._finish(folder.path, key, snap.signature, DONE, batch_id=batch_id)
        after = list_entries(folder.path, self.settings)[0]
        tops = {folder.path / op.target.relative_to(folder.path).parts[0]
                for op in plan.selected_ops() if op.target.is_relative_to(folder.path)}
        for key, paths in after.items():
            if not tops & set(paths):
                continue
            row = self._row(key)
            # new from this batch, or an already handled folder we added to: handled as it is now
            if key in before and key not in snaps and not (
                    row is not None and row["state"] == DONE and row["signature"] == before[key]):
                continue
            try:
                signature = snapshot(paths, self.settings).signature
            except OSError:
                continue
            self._set(folder.path, key, signature=signature, state=DONE, batch_id=batch_id, message="",
                      reason="", accept=0)
            self._remember(key, signature, DONE, "", batch_id)

    def _failed(self, folder: WatchFolder, settings: Settings, groups: dict[Path, list[Path]],
                snaps: dict[Path, Snapshot], report: executor.ExecutionReport) -> None:
        """Roll the batch back, then wait, retry later or quarantine."""
        why = next((r.message for r in report.results if r.state is not OpState.DONE), "operation failed")
        batch = report.batch_id
        try:
            undo = self.history.build_undo_plan(batch, settings)
            done = executor.execute(undo, settings, history=self.history, kind=KIND_UNDO,
                                    undo_of=batch).summary() if undo.operations or undo.cleanup_dirs else None
            complete = (done is None or not (done["failed"] or done["skipped"])) and all(
                snapshot(groups[k], self.settings).signature == s.signature for k, s in snaps.items())
        except Exception as exc:  # noqa: BLE001 - whatever happened, the rollback is not proven
            log.warning("watch: rollback of %s failed: %s", batch, exc)
            complete = False
        if not complete:
            for k, s in snaps.items():
                self._finish(folder.path, k, s.signature, FAILED,
                             f"{why}; rollback incomplete, check batch {batch[:8]}",
                             reason="rollback", batch_id=batch)
            return
        waiting = (not _online(folder.path) or (folder.destination is not None and not _online(folder.destination)))
        for key, snap in snaps.items():
            attempts = self._row(key)["attempts"] + (0 if waiting else 1)
            if attempts >= self.max_attempts:
                self._quarantine(folder, settings, key, groups[key], snap, why)
                continue
            delay = max(self.grace, self.interval) * (2 ** max(0, attempts - 1))
            self._set(folder.path, key, state=SETTLING, attempts=attempts, batch_id="",
                      next_try=self.clock() + delay, message=f"rolled back: {why}")
            self.event("warning", key, f"rolled back (attempt {attempts}): {why}")

    def _quarantine(self, folder: WatchFolder, settings: Settings, key: Path, paths: list[Path],
                    snap: Snapshot, why: str) -> None:
        stamp = datetime.fromtimestamp(self.clock()).strftime("%Y%m%d-%H%M%S")
        target = folder.path / FAILED_DIR_NAME / f"{stamp}-{self._row(key)['id']}"
        plan = OperationPlan(Mode.PLEX)
        for path in paths:
            op = Operation(source=path, target=target / path.name, op_type=OpType.MOVE,
                           proposed_name=path.name, reason="Failed too many times")
            op.scope_root = folder.path
            plan.operations.append(op)
        plan.protected_dirs = [folder.path]
        report = executor.execute(plan, settings, history=self.history)
        summary = report.summary()
        if summary["failed"] or summary["skipped"]:
            self._finish(folder.path, key, snap.signature, FAILED,
                         f"{why}; could not quarantine, check batch {report.batch_id[:8]}",
                         reason="rollback", batch_id=report.batch_id)
        else:
            self._finish(folder.path, key, snap.signature, QUARANTINED, f"{why} (moved to {target})",
                         batch_id=report.batch_id)

    # -- loop -------------------------------------------------------------------------------
    def pending(self) -> bool:
        """Something may still move without a user action."""
        self.open()
        return self._con.execute("SELECT 1 FROM entries WHERE state IN (?,?)",
                                 (SETTLING, QUEUED)).fetchone() is not None

    def troubled(self, since: float) -> bool:
        """An entry failed (or was rolled back) at or after ``since``."""
        self.open()
        return self._con.execute(
            "SELECT 1 FROM entries WHERE updated >= ? AND (state IN (?,?) OR attempts > 0)",
            (since, FAILED, QUARANTINED)).fetchone() is not None

    def run(self, stop: threading.Event) -> None:
        self.open()
        try:
            while not stop.is_set():
                try:
                    self.tick(stop)
                except Exception as exc:
                    log.warning("watch tick failed", exc_info=True)
                    self.event("error", "", f"pass failed: {exc}")
                stop.wait(self.interval)
        finally:
            self.close()


def supported_and_valid(settings: Settings) -> bool:
    """At least one enabled folder the watcher can work on (an offline one counts)."""
    return any(f.enabled and f.supported for f in parse_folders(settings)[0])
