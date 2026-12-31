"""The service's state (one working list, one job, the folder watcher) and the handlers of docs/DSM_API.md.

``Api.lock`` guards the session between request threads; while a job runs it belongs to the job
thread and the requests answer ``busy``. Reads only look at values replaced in one assignment.
"""

from __future__ import annotations

import copy
import fcntl
import logging
import os
import re
import sqlite3
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cleanname import __version__
from cleanname.core import tmdb, watch
from cleanname.core.cleanup import apply_execution, build_cleanup_plan, list_quarantine, quarantine_roots
from cleanname.core.cleanup_view import human_size
from cleanname.core.config import (
    Settings,
    app_support_dir,
    load_settings,
    save_settings,
    save_tmdb_token,
    tmdb_token,
)
from cleanname.core.executor import ExecutionReport, execute
from cleanname.core.history import (
    KIND_CLEANUP,
    KIND_EMPTY_QUARANTINE,
    KIND_UNDO,
    BatchRecord,
    BatchSummary,
    HistoryStore,
)
from cleanname.core.inplace import CONTENT_CHOICES, CONTENT_LABELS, STATUS_FILTERS, TYPE_FILTERS, is_video
from cleanname.core.library_index import FolderIndex
from cleanname.core.models import MediaItem, Mode, OpState
from cleanname.core.naming_format import PRESETS, apply_preset
from cleanname.core.planner import PlanCancelled
from cleanname.core.problems import ERROR_STATUSES, REFRESH, repair_of
from cleanname.core.session import STAGE_SAVING, Session, current_paths
from cleanname.core.shortcut_state import ShortcutRecord, load_shortcut_state, save_shortcut_state
from cleanname.core.structural import ActionCategory
from cleanname.dsm import READ_ACTIONS, WRITE_ACTIONS
from cleanname.dsm.views import FOLDER_ID, View, build_view, cleanup_answer, recheck, size_node

log = logging.getLogger("cleanname.dsm.api")

VOLUMES_ROOT = Path("/")
_VOLUME_NAME = re.compile(r"volume(USB|SATA)?\d+")
_LANGUAGE = re.compile(r"[a-z]{2}(-[A-Z]{2})?")
_BAD_COLON = set('/\\:*?"<>|')
MAX_DETAILS = 200
_SYSTEM_FOLDERS = ("#recycle", "#snapshot")
_NOT_COUNTED = frozenset({"@eaDir", *_SYSTEM_FOLDERS})
MOVED_DELAY = 3.0  # the watcher moves files one by one: read again once
_WATCH_KEYS = ("path", "type", "destination", "collections", "preset", "enabled")
_TITLE_CASE = [["auto", "Auto"], ["preserve", "Preserve"], ["title", "Title Case"]]
_SEPARATOR = [["space", "Spaces"], ["dot", "Dots"]]
_COLLECTION_MODES = [["off", "Off"], ["sequels", "Sagas and sequels"], ["distributor", "Studio"]]
_COLLECTION_SORTS = [["name", "By name"], ["date", "By release date"]]
_CLEANUP_ACTIONS = [["quarantine", "Quarantine"], ["delete", "Delete permanently"]]
_TYPE_LABELS = {"film": "Films", "serie": "Series"}
#: settings key -> (section, attribute, accepted values or None for a boolean)
_SETTINGS = {
    "movie_folders": ("naming", "movie_folders", None),
    "title_case": ("clean", "title_case", _TITLE_CASE),
    "word_separator": ("clean", "word_separator", _SEPARATOR),
    "collections_mode": ("collections", "mode", _COLLECTION_MODES),
    "collections_sort": ("collections", "sort", _COLLECTION_SORTS),
    "online_enabled": ("metadata", "online_enabled", None),
    "replace_episode_titles": ("metadata", "replace_episode_titles", None),
    "cleanup_action": ("cleanup", "action", _CLEANUP_ACTIONS),
}
_SHARE_HELP = ("CleanName cannot read this folder: give the user \"cleanname\" access in Control Panel > "
               "Shared Folder > Edit > Permissions > System internal user.")


class ApiError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# -- paths ------------------------------------------------------------------------------------------

def safe_folder(value: object) -> Path:
    """The real path of ``value`` when it is a folder inside a shared folder, else ``forbidden_path``."""
    refused = ApiError("forbidden_path", f"this folder cannot be used: {value}")
    if not isinstance(value, str) or not value.startswith("/") or "\0" in value:
        raise refused
    real = Path(os.path.realpath(value))
    try:
        parts = real.relative_to(os.path.realpath(VOLUMES_ROOT)).parts
    except ValueError:
        raise refused from None
    if (len(parts) < 2 or not _VOLUME_NAME.fullmatch(parts[0])
            or any(p.startswith("@") or p in _SYSTEM_FOLDERS for p in parts[1:]) or not os.path.isdir(real)):
        raise refused
    return real


def _is_share(folder: Path) -> bool:
    return len(folder.relative_to(os.path.realpath(VOLUMES_ROOT)).parts) == 2


class _Session(Session):
    """A shared folder is a container: read for what it holds, never itself proposed for renaming."""

    #: ``View.dependents`` while a check is answered: they only change with the list, and cost most of it
    known_dependents: dict | None = None

    def dependents_by_folder(self, by_id: Any) -> dict:
        return super().dependents_by_folder(by_id) if self.known_dependents is None else self.known_dependents

    def _container_dirs(self) -> set[Path]:
        root = Path(os.path.realpath(VOLUMES_ROOT))
        return super()._container_dirs() | {
            p for p in map(Path, self.settings.bookmarks) if p.is_relative_to(root) and _is_share(p)}


def _subfolders(path: Path) -> list[Path]:
    try:
        return sorted(p for p in path.iterdir() if p.is_dir())
    except OSError as exc:
        log.warning("cannot list %s: %s", path, exc)
        return []


def shares() -> list[dict[str, Any]]:
    return [
        {
            "path": str(share),
            "readable": os.access(share, os.R_OK | os.X_OK),
            "writable": os.access(share, os.W_OK | os.X_OK),
        }
        for volume in _subfolders(VOLUMES_ROOT)
        if _VOLUME_NAME.fullmatch(volume.name)
        for share in _subfolders(volume)
        if not share.name.startswith(("@", "#", "."))
    ]


def _entries(folder: Path) -> list[os.DirEntry]:
    """Visible, non-system entries of ``folder`` (links left out); ``invalid`` when unreadable."""
    try:
        with os.scandir(folder) as it:
            return sorted((e for e in it if not e.name.startswith((".", "@")) and e.name not in _SYSTEM_FOLDERS
                           and not e.is_symlink()), key=lambda e: e.name.casefold())
    except OSError:
        raise ApiError("invalid", _SHARE_HELP) from None


# -- what a cleanup may still touch -----------------------------------------------------------------

def _signature(path: Path | str) -> tuple[int, ...]:
    """What tells a file from another one at the same path; a folder's content may change (we empty it)."""
    st = os.lstat(path)
    if stat.S_ISDIR(st.st_mode):
        return st.st_dev, st.st_ino
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _changed(path: Path, found: tuple[int, ...] | None) -> str:
    """Why this detected entry must be left alone ("" when it is still the one that was found)."""
    if os.path.realpath(path.parent) != str(path.parent):
        return "its folder was replaced by a link"
    try:
        now = _signature(path)
    except OSError:
        return "no longer there"
    return "" if now == found else "changed since it was found"


def _same_folder(path: str) -> None:
    """``forbidden_path`` unless ``path`` still is itself (not a link to another place)."""
    if str(safe_folder(path)) != path:
        raise ApiError("forbidden_path", f"this folder was replaced by a link: {path}")


def _plural(n: int, word: str = "item") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _outcome(verb: str, report: ExecutionReport) -> dict[str, Any]:
    summary = report.summary()
    skipped = summary["skipped"] + len(report.preflight_skipped)
    details = [f"{r.source.name}: {r.message}" for r in report.results
               if r.state in (OpState.FAILED, OpState.SKIPPED)]
    details += [f"{Path(p).name}: {m}" for p, m in report.preflight_skipped.items()]
    return {"ok": summary["failed"] == 0, "cancelled": report.cancelled,
            "message": f"{verb} {_plural(summary['done'])}; {skipped} skipped, {summary['failed']} failed",
            "details": details[:MAX_DETAILS]}


def _files_are_moving() -> bool:
    """Does an apply (the watcher's included) hold the lock of ``executor.execute``?"""
    with open(app_support_dir() / "apply.lock", "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _done_moves(report: ExecutionReport) -> list[tuple[Path, Path]]:
    return [(r.source, r.target) for r in report.results if r.state is OpState.DONE]


# -- watched folders --------------------------------------------------------------------------------

class _Watching:
    """The thread of the folder watcher (``ui.watch_dialog.WatchService`` without Qt)."""

    def __init__(self, history: HistoryStore, moved: Callable[[str], None]) -> None:
        self.history = history
        self.moved = moved
        self.text = "No active folder"
        self.thread: threading.Thread | None = None
        self.stop = threading.Event()

    def start(self, settings: Settings) -> None:
        """(Re)start with ``settings``; the previous worker finishes its current entry first."""
        self.stop.set()
        previous = self.thread
        self.stop = threading.Event()
        wanted = any(isinstance(f, dict) and f.get("enabled", True) and f.get("type") in watch.SUPPORTED_TYPES
                     for f in settings.watch.folders)
        self.text = "Watching" if wanted else "No active folder"
        if not wanted and previous is None:
            return
        self.thread = threading.Thread(
            target=self._run, args=(previous, copy.deepcopy(settings) if wanted else None, self.stop),
            name="folder-watcher", daemon=True)
        self.thread.start()

    @property
    def active(self) -> bool:
        return self.thread is not None and self.thread.is_alive() and self.text == "Watching"

    def _on_event(self, _level: str, path: str, message: str) -> None:
        if message == watch.DONE or message.startswith(watch.QUARANTINED):
            self.moved(path)

    def _run(self, previous: threading.Thread | None, settings: Settings | None, stop: threading.Event) -> None:
        if previous is not None:
            previous.join()
        if stop.is_set() or settings is None:
            return
        try:
            if not watch.supported_and_valid(settings):
                self.text = "No active folder"
                return
            watcher = watch.Watcher(settings, HistoryStore(self.history.root), on_event=self._on_event)
            watcher.open()
            watcher.run(stop)
        except watch.WatcherBusy:
            self.text = "Running in another process"
        except Exception as exc:
            log.warning("folder watcher stopped", exc_info=True)
            self.text = f"Stopped: {exc}"


# -- the API ----------------------------------------------------------------------------------------

class Api:
    def __init__(self) -> None:
        self.session = _Session(load_settings(), Mode.PLEX, library_index=FolderIndex(skip=_NOT_COUNTED))
        self.history = HistoryStore()
        self.state = load_shortcut_state()
        self.watching = _Watching(self.history, self._moved)
        self.lock = threading.RLock()
        self.cancel_event = threading.Event()
        self.job: dict[str, Any] | None = None
        self.last: dict[str, Any] | None = None
        # Never restarts at a value a window opened before a service restart may still hold.
        self.view = View(revision=time.time_ns() // 1_000_000)
        self.cleanup: tuple[dict, Any, dict] | None = None  # (answer, report, entry id -> candidate)
        self._thread: threading.Thread | None = None
        self._job_id = 0
        self._closing = False
        self._moved_in: set[str] = set()  # shortcuts the watcher moved files into, not read again yet
        self._moved_timer: threading.Timer | None = None
        self._publish()

    @property
    def settings(self) -> Settings:
        return self.session.settings

    def handlers(self) -> dict[str, Callable[[dict[str, Any], str], Any]]:
        def bind(call: Callable[[dict], Any]) -> Callable[[dict[str, Any], str], Any]:
            return lambda params, user: call(params)

        return {name: bind(getattr(self, f"do_{name}")) for name in (READ_ACTIONS | WRITE_ACTIONS) - {"probe"}}

    def start(self) -> None:
        self.watching.start(self.settings)
        with self.lock:
            if self.settings.bookmarks:
                self._start("load", "starting", self._load)

    def close(self, timeout: float = 50) -> None:
        """Cancel the job, stop the watcher and wait for both, ``timeout`` seconds at most."""
        deadline = time.monotonic() + timeout
        with self.lock:
            self._closing = True
            if self._moved_timer is not None:
                self._moved_timer.cancel()
        self.cancel_event.set()
        self.watching.stop.set()
        for thread in (self._thread, self.watching.thread):
            if thread is not None:
                thread.join(max(0.0, deadline - time.monotonic()))
        self.session.edits_store.flush()

    # -- jobs -------------------------------------------------------------------------------------
    def _check_free(self) -> None:
        if self.job is not None:
            raise ApiError("busy", "CleanName is busy: wait for the current task to finish")

    def _start(self, kind: str, phase: str, work: Callable[[], dict[str, Any]]) -> dict[str, int]:
        """Run ``work`` in the background (``self.lock`` held, no job running)."""
        self._job_id += 1
        self.cancel_event = threading.Event()
        now = time.time()
        self.job = {"id": self._job_id, "kind": kind, "phase": phase, "done": 0, "total": 0, "files": 0,
                    "folders": 0, "found": 0, "shortcut": "", "shortcut_index": 0, "shortcut_count": 0,
                    "current": "", "started_at": now, "phase_started_at": now}
        self._thread = threading.Thread(target=self._run, args=(work,), name=f"job-{kind}", daemon=True)
        self._thread.start()
        return {"job": self._job_id}

    def _run(self, work: Callable[[], dict[str, Any]]) -> None:
        job = self.job
        assert job is not None
        last = {"id": job["id"], "kind": job["kind"], "ok": False, "cancelled": False, "code": "",
                "message": "", "details": []}
        try:
            last.update(work())
        except PlanCancelled:
            last.update(cancelled=True, message="Cancelled")
        except Exception as exc:
            log.exception("%s failed", job["kind"])
            last.update(message=f"The task failed: {exc}")
        finally:
            try:
                self._publish()
            except Exception:
                log.exception("cannot rebuild the list")
            self.last = last  # before ``job``: a reader that sees no job sees its outcome
            self.job = None

    def _publish(self, *, force: bool = False) -> None:
        self._record_counts()
        view = build_view(self.session, self.state)
        view.revision = self.view.revision + (force or view.content() != self.view.content())
        self.view = view

    def _record_counts(self) -> None:
        """Keep the shortcut results current: they are the badges until the list is loaded again."""
        s, changed = self.session, False
        for origin in set(s.loaded_fresh_origins()) & set(s.bookmarks):
            count, pending = s.origin_counts(origin)
            record = self.state.get(origin) or ShortcutRecord()
            if (record.to_rename, record.pending) != (count, pending):
                record.to_rename, record.pending = count, pending
                self.state.set(origin, record)
                changed = True
        if changed:
            self._save_state()

    def _save_state(self) -> None:
        try:
            save_shortcut_state(self.state)
        except OSError as exc:
            log.warning("cannot save the shortcut results: %s", exc)

    def _progress(self, phase: str, **fields: Any) -> None:
        job = self.job
        assert job is not None
        if job["phase"] != phase:
            fields = {"done": 0, "total": 0, "current": "", "phase_started_at": time.time(), **fields}
        self.job = {**job, **fields, "phase": phase}

    def _stepper(self, phase: str) -> Callable[..., None]:
        return lambda done, total, *_: self._progress(phase, done=done, total=total)

    def _plan(self) -> None:
        """Never cancellable: the pending count must match the list."""
        self._progress("planning")
        self.session.refresh_plan()

    def _keep_going(self) -> None:
        """After a cancelled write, the list is still brought up to date (unless the service stops)."""
        if not self._closing:
            self.cancel_event = threading.Event()

    # -- reading the shortcuts --------------------------------------------------------------------
    def _verify(self, paths: list[str]) -> dict[str, Any]:
        """Read these shortcuts one by one, then plan. Returns the job's outcome."""
        s, cancel = self.session, self.cancel_event
        videos = {f".{e.lower()}" for e in s.settings.extensions.video}

        def seen(path: Path, is_dir: bool) -> None:
            job = self.job
            key = "folders" if is_dir else "files"
            found = not is_dir and path.suffix.lower() in videos
            self._progress("scanning", current=path.name, found=job["found"] + found, **{key: job[key] + 1})

        def stage(name: str) -> None:
            self._progress("saving" if name == STAGE_SAVING else "analyzing")

        files = rename = compliant = read = 0
        details: list[str] = []
        for index, path in enumerate(paths, 1):
            if cancel.is_set():
                break
            self._progress("scanning", shortcut=path, shortcut_index=index, shortcut_count=len(paths), current="")
            if os.path.isdir(path) and not os.access(path, os.R_OK | os.X_OK):
                details.append(f"{path}: {_SHARE_HELP}")
                continue
            fresh = path not in s.loaded_origins and not s.has_cache(path, allow_stale=True)
            result = s.verify([path], cancel=cancel, on_path=seen, progress=self._stepper("analyzing"),
                              on_stage=stage)
            if cancel.is_set():
                if fresh:  # half read: it stays "not scanned", here and after a restart
                    s.remove_origin(path)
                    s.loaded_origins.discard(path)
                    s.analysis_cache.forget(path)
                break
            for key, record in result.records.items():
                self.state.set(key, record)
            read += 1
            files += result.files_scanned
            compliant += result.compliant
            details += [f"{p}: folder not found" for p in result.missing] + result.warnings
        self._save_state()
        self._progress("analyzing", shortcut="", current="")
        if not cancel.is_set() and self._lookup():
            s.save_analysis_cache(s.loaded_fresh_origins())
        self._plan()
        rename = sum(s.origin_counts(p)[0] for p in paths)
        return {"ok": not cancel.is_set(), "cancelled": cancel.is_set(), "details": details[:MAX_DETAILS],
                "message": "Cancelled" if cancel.is_set() else
                f"Read {_plural(read, 'shortcut')}: {_plural(files, 'file')}, {rename} to rename, "
                f"{compliant} already compliant"}

    def _lookup(self) -> bool:
        """The online lookup, when it is set up. True when the list was analysed again with its answers."""
        s, cancel = self.session, self.cancel_event
        if not (s.items and s.settings.metadata.online_enabled and tmdb_token()):
            return False
        self._progress("looking up")
        try:
            tmdb.lookup(s.items, s.settings, cancel=cancel, progress=self._stepper("looking up"))
        except tmdb.TmdbError as exc:
            log.warning("online lookup: %s", exc)
        if cancel.is_set():
            return False
        self._progress("analyzing")
        return s.analyze(cancel=cancel, progress=self._stepper("analyzing"))

    def _load(self) -> dict[str, Any]:
        """The list as it was, from the analysis cache; shortcuts cached under other settings are read."""
        s = self.session
        cached = [b for b in s.bookmarks if s.has_cache(b, allow_stale=True)]
        for index, path in enumerate(cached, 1):
            if self.cancel_event.is_set():
                break
            self._progress("starting", shortcut=path, shortcut_index=index, shortcut_count=len(cached))
            s.load_cached([path], allow_stale=True)
        stale = [p for p in s.bookmarks if p in s.stale_origins and os.path.isdir(p)]
        if stale:
            return self._verify(stale)
        self._plan()
        return {"ok": True, "message": f"{_plural(len(s.items), 'item')} listed"}

    def _moved(self, path: str) -> None:
        """Watcher thread: it moved ``path``."""
        hit = [b for b in list(self.settings.bookmarks) if Path(path).is_relative_to(b)]
        with self.lock:
            self.cleanup = None
            if hit:
                self._moved_in.update(hit)
                self._schedule_moved()

    def _schedule_moved(self) -> None:
        if self._moved_timer is not None:
            self._moved_timer.cancel()
        if not self._closing:
            self._moved_timer = threading.Timer(MOVED_DELAY, self._read_moved)
            self._moved_timer.daemon = True
            self._moved_timer.start()

    def _read_moved(self) -> None:
        with self.lock:
            if self.job is not None:
                self._schedule_moved()
                return
            paths = [b for b in self.settings.bookmarks if b in self._moved_in]
            self._moved_in.clear()
            if paths and not self._closing:
                self._start("refresh", "scanning", lambda: self._verify(paths))

    # -- reads ------------------------------------------------------------------------------------
    def do_status(self, params: dict) -> dict:
        job, view = self.job, self.view
        if job is not None:
            job = {**job, "cancelling": self.cancel_event.is_set()}
        magic = self._magic()
        return {"version": __version__, "revision": view.revision, "job": job, "last": self.last,
                "shortcuts": [{**s, "magic": s["path"] in magic} for s in view.shortcuts],
                "pending": view.pending, "watch": self.watching.text, "watch_active": self.watching.active}

    def _magic(self) -> set[str]:
        return {f["path"] for f in self.settings.watch.folders
                if isinstance(f, dict) and f.get("path") and f.get("enabled", True)
                and f.get("type") in watch.SUPPORTED_TYPES}

    def do_browse(self, params: dict) -> dict:
        """Only the folders the package may write to: nothing can be done in the others."""
        path = params.get("path") or ""
        if path == "":
            return {"path": "", "folders": [
                {"path": s["path"], "name": Path(s["path"]).name, "readable": s["readable"]}
                for s in shares() if s["writable"]]}
        folder = safe_folder(path)
        return {"path": str(folder), "folders": [
            {"path": e.path, "name": e.name, "readable": os.access(e.path, os.R_OK | os.X_OK)}
            for e in _entries(folder)
            if not e.name.startswith("#") and e.is_dir() and os.access(e.path, os.W_OK | os.X_OK)]}

    def do_items(self, params: dict) -> dict:
        view = self.view
        return {"revision": view.revision, "pending": view.pending, "counts": view.counts, "rows": view.rows,
                "folders": view.folders}

    def do_actions(self, params: dict) -> dict:
        view = self.view
        return {"revision": view.revision, "collections_active": view.collections_active, "tabs": view.tabs}

    def do_sizes(self, params: dict) -> dict:
        path = params.get("path") or ""
        bookmarks = list(self.settings.bookmarks)
        rel = ""
        if path:
            folder = safe_folder(path)
            inside = [b for b in bookmarks if folder.is_relative_to(b)]
            if not inside:
                raise ApiError("not_found", "this folder is not inside a shortcut")
            bookmarks = [max(inside, key=len)]
            rel = "/".join(folder.relative_to(bookmarks[0]).parts)
        else:  # a shortcut inside another one is already counted
            bookmarks = [b for b in bookmarks
                         if not any(Path(b) != Path(o) and Path(b).is_relative_to(o) for o in bookmarks)]
        # its own connection: one per request thread would otherwise stay open for ever
        index = FolderIndex(self.session.library_index.path)
        try:
            summaries = {b: index.summary(b) for b in bookmarks}
            measured = [b for b, summary in summaries.items() if summary is not None]
            dates = [d for d in (summaries[b].scanned_datetime() for b in measured) if d is not None]
            nodes = [size_node(index.tree_sizes(b, rel, depth=4 if path else 3), b) for b in measured]
        except (sqlite3.Error, OSError) as exc:
            raise ApiError("invalid", f"the sizes cannot be read: {exc}") from None
        finally:
            index.close()
        root = None
        if nodes and path:
            root = nodes[0]
        elif nodes:
            root = {"name": "All shortcuts", "path": "", "size": sum(n["size"] for n in nodes), "is_dir": True,
                    "children": sorted(nodes, key=lambda n: -n["size"])}
        return {"path": path, "measured_at": min(dates).timestamp() if dates else None,
                "missing": [b for b in bookmarks if b not in measured], "root": root}

    def do_cleanup(self, params: dict) -> dict | None:
        found = self.cleanup
        return found[0] if found else None

    def do_quarantine(self, params: dict) -> dict:
        return {"roots": [{"root": str(q.root), "files": len(q.files), "size": q.total_size}
                          for q in self._quarantines()]}

    def _quarantines(self) -> list:
        """Quarantines of the shortcuts and of every folder a cleanup really used."""
        roots = quarantine_roots(self.settings.bookmarks, self.settings, allow_volume_root=True)
        name = self.settings.cleanup.quarantine_dir_name
        for record in self.history.records():
            if record.summary.kind == KIND_CLEANUP:
                roots += [q.parent for t in self._quarantined(record) for q in t.parents if q.name == name]
        found = []
        for root in dict.fromkeys(roots):
            try:
                _same_folder(str(root))
            except ApiError:
                continue
            listing = list_quarantine(root, self.settings)
            if listing.files or listing.dirs:
                found.append(listing)
        return found

    @staticmethod
    def _quarantined(record: BatchRecord) -> list[Path]:
        """Where a cleanup batch moved its files (a deleted file has no other place)."""
        ops = [*record.ops, *(record.planned if record.footer is None else [])]
        return [o.target for o in ops if o.source != o.target]

    def _undoable(self, record: BatchRecord) -> bool:
        """What ``cli undo`` accepts, when there is something to put back."""
        batch = record.summary
        if batch.kind in (KIND_UNDO, KIND_EMPTY_QUARANTINE) or batch.undone:
            return False
        if batch.counts.get("done", 0) == 0 and batch.complete:
            return False
        return batch.kind != KIND_CLEANUP or any(map(os.path.lexists, self._quarantined(record)))

    def do_history(self, params: dict) -> dict:
        return {"batches": [
            {"id": b.id, "created_at": b.created_at.timestamp(), "kind": b.kind,
             **{k: b.counts.get(k, 0) for k in ("done", "failed", "skipped")},
             "complete": b.complete, "undone": b.undone, "undoable": self._undoable(record)}
            for record in self.history.records()[:200] for b in [record.summary]]}

    def do_history_detail(self, params: dict) -> dict:
        try:
            record = self.history.load_batch(params.get("id") or "")
        except KeyError:
            raise ApiError("not_found", "unknown operation batch") from None
        return {"id": record.summary.id, "ops": [
            {"source": str(o.source), "target": str(o.target), "state": o.state, "message": o.message}
            for o in record.ops]}

    def do_watch(self, params: dict) -> dict:
        settings = self.settings
        defaults = {"path": "", "type": "", "destination": "", "collections": "off", "preset": "",
                    "enabled": True}
        return {
            "paused": watch.is_paused(), "status": self.watching.text,
            "folders": [{k: f.get(k, defaults[k]) for k in _WATCH_KEYS}
                        for f in settings.watch.folders if isinstance(f, dict)],
            "errors": watch.parse_folders(settings)[1],
            "entries": [{k: e[k] for k in ("id", "path", "state", "message", "batch_id", "updated")}
                        for e in watch.entries()],
            "events": watch.events(50)[::-1],
        }

    def do_settings(self, params: dict) -> dict:
        settings = self.settings
        preset = next((name for name, data in PRESETS.items()
                       if all(getattr(settings.naming, k) == v for k, v in data["templates"].items())
                       and data["word_separator"] in (None, settings.clean.word_separator)), "")
        values = {key: getattr(getattr(settings, section), name)
                  for key, (section, name, _) in _SETTINGS.items()}
        values.update(preset=preset, colon_replacement=settings.clean.colon_replacement,
                      language=settings.metadata.language)
        presets = [[name, name] for name in PRESETS]
        return {"values": values, "token_set": bool(tmdb_token()), "choices": {
            "preset": presets, "title_case": _TITLE_CASE, "word_separator": _SEPARATOR,
            "collections_mode": _COLLECTION_MODES, "collections_sort": _COLLECTION_SORTS,
            "content_type": [list(c) for c in CONTENT_CHOICES], "cleanup_action": _CLEANUP_ACTIONS,
            "type_filter": [[key, label] for label, key in TYPE_FILTERS],
            "status_filter": [[key, label] for label, key in STATUS_FILTERS],
            "watch_type": [[t, _TYPE_LABELS.get(t, t.capitalize())] for t in watch.SUPPORTED_TYPES],
            "watch_preset": [["", "Default for this type"], *presets]}}

    # -- writes -----------------------------------------------------------------------------------
    def do_shortcut_add(self, params: dict) -> dict:
        magic = params.get("magic", False)
        if not isinstance(magic, bool):
            raise ApiError("invalid", "magic must be true or false")
        folder = safe_folder(params.get("path"))
        _entries(folder)  # unreadable: said at once
        path = str(folder)
        with self.lock:
            self._check_free()
            if magic:
                others = [f for f in self.settings.watch.folders if not (isinstance(f, dict) and f.get("path") == path)]
                new = {"path": path, "type": "auto", "collections": self.settings.collections.mode, "enabled": True}
                self._set_watched([*others, new])
            self.session.add_bookmark(path)
            self._publish()
            return self._start("shortcut_add", "scanning", lambda: self._verify([path]))

    def do_shortcut_remove(self, params: dict) -> dict:
        with self.lock:
            self._check_free()
            path = self._shortcuts([params.get("path")])[0]
            if path in self._magic():  # a folder that left the list must not go on being renamed
                self._set_watched([f for f in self.settings.watch.folders
                                   if not (isinstance(f, dict) and f.get("path") == path)])
            self.session.remove_bookmark(path)
            self.session.remove_origin(path)
            self.state.remove(path)
            self._save_state()
            self.cleanup = None
            self.session.refresh_plan(origins=set())
            self._publish()
        return {}

    def _set_watched(self, folders: list) -> None:
        """Validate, save and watch these folders (``self.lock`` held)."""
        trial = copy.deepcopy(self.settings)
        trial.watch.folders = folders
        errors = watch.parse_folders(trial)[1]
        if errors:
            raise ApiError("invalid", "; ".join(errors))
        self.settings.watch.folders = folders
        save_settings(self.settings)
        self.watching.start(self.settings)

    def _shortcuts(self, paths: object) -> list[str]:
        """These shortcuts, or every one for an empty list; ``not_found`` for anything else."""
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            raise ApiError("invalid", "expected a list of paths")
        known = self.settings.bookmarks
        if any(p not in known for p in paths):
            raise ApiError("not_found", "this folder is not in the shortcuts")
        return list(dict.fromkeys(paths)) or list(known)

    def _folders(self, params: dict) -> list[str]:
        """The folders a job is asked to walk: safe ones, given ones or every available shortcut."""
        paths = params.get("paths")
        if not isinstance(paths, list):
            raise ApiError("invalid", "expected a list of paths")
        if paths:
            return list(dict.fromkeys(str(safe_folder(p)) for p in paths))
        found = []
        for path in self.settings.bookmarks:
            try:
                found.append(str(safe_folder(path)))
            except ApiError as exc:
                log.warning("skipped: %s", exc.message)
        return found

    def do_refresh(self, params: dict) -> dict:
        with self.lock:
            self._check_free()
            paths = self._shortcuts(params.get("paths"))
            for path in paths:
                if os.path.isdir(path):
                    safe_folder(path)
            if not paths:
                return {"job": None}
            return self._start("refresh", "scanning", lambda: self._verify(paths))

    def _targets(self, ids: object) -> list[MediaItem]:
        """The items behind row ids of either view (a row without an item of its own: those below it)."""
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ApiError("invalid", "expected a list of ids")
        by_id = self.session.item_map()
        out: dict[str, MediaItem] = {}
        for ident in ids:
            item = by_id.get(ident.removeprefix(FOLDER_ID))
            owners = [item.id] if item else self.view.owners.get(ident)
            if owners is None:
                raise ApiError("not_found", "this item is no longer in the list")
            out.update((o, by_id[o]) for o in owners)
        return list(out.values())

    def do_edit(self, params: dict) -> dict:
        ids, name, kind = params.get("ids"), params.get("name"), params.get("type")
        if not all(v is None or isinstance(v, str) for v in (name, kind)):
            raise ApiError("invalid", "name and type must be text or null")
        if any(part.startswith("@") or part in (*_SYSTEM_FOLDERS, "..") for part in re.split(r"[/\\]", name or "")):
            raise ApiError("invalid", "this name is reserved by the NAS")
        with self.lock:
            self._check_free()
            items = self._targets(ids)
            if "name" in params and (len(ids) != 1 or len(items) != 1
                                     or items[0].id != ids[0].removeprefix(FOLDER_ID)):
                raise ApiError("invalid", "a name is given to exactly one item")
            videos = [i.id for i in items if is_video(i)]
            if "type" in params and (not videos or (kind is not None and kind not in CONTENT_LABELS)):
                raise ApiError("invalid", "this content type cannot be set on this item")
            if not items or ("name" not in params and "type" not in params):
                return {"job": None}

            def work() -> dict[str, Any]:
                if "type" in params:  # first: a new type resets the name
                    self.session.set_content_types(videos, kind)
                if "name" in params:
                    self.session.set_user_name(items[0].id, name)
                self._plan()
                return {"ok": True, "message": "Updated"}

            return self._start("edit", "analyzing", work)

    def do_ignore(self, params: dict) -> dict:
        value = params.get("value")
        if not isinstance(value, bool):
            raise ApiError("invalid", "value must be true or false")
        with self.lock:
            self._check_free()
            items = [i.id for i in self._targets(params.get("ids"))]
            if not items:
                return {"job": None}

            def work() -> dict[str, Any]:
                self.session.set_ignored(items, value)
                self._plan()
                return {"ok": True, "message": f"{'Ignored' if value else 'No longer ignored'}: "
                                               f"{_plural(len(items), 'item')}"}

            return self._start("ignore", "analyzing", work)

    def do_check(self, params: dict) -> dict:
        value, ids = params.get("value"), params.get("ids")
        if not isinstance(value, bool) or not (isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
            raise ApiError("invalid", "expected ids and a true or false value")
        with self.lock:
            self._check_free()
            if any(i not in self.view.owners for i in ids):
                raise ApiError("not_found", "this item is no longer in the list")
            by_id = self.session.item_map()
            self.session.set_checked([by_id[o] for i in ids for o in self.view.owners[i]], value)
            self.session.known_dependents = self.view.dependents
            try:  # revision grows even if nothing moved: another window must not apply what it does not show
                self.view, changed = recheck(self.view, self.session, ids)
            finally:
                self.session.known_dependents = None
            return {"checked": changed, "pending": self.view.pending, "revision": self.view.revision}

    def do_apply(self, params: dict) -> dict:
        with self.lock:
            self._check_free()
            if params.get("revision") != self.view.revision or params.get("pending") != self.view.pending:
                raise ApiError("stale", "the list changed: check it again before applying")
            if not any(self.view.pending.values()):
                return {"job": None}
            return self._start("apply", "applying", lambda: self._apply(self.session.accepted_ids()))

    def _apply(self, accepted: set[str]) -> dict[str, Any]:
        self._progress("applying")
        self.cleanup = None
        report = self.session.apply(self.history, item_filter=lambda i: i.id in accepted,
                                    cancel=self.cancel_event, progress=self._stepper("applying"))
        self._follow(report)
        return _outcome("Renamed", report)

    def _follow(self, report: ExecutionReport) -> None:
        """What is kept by path follows the folders an Apply or an Undo renamed."""
        self.state.remap(self.session.take_bookmark_moves())
        moves = _done_moves(report)
        folders = copy.deepcopy(self.settings.watch.folders)
        for folder in folders:
            for key in ("path", "destination"):
                if isinstance(folder, dict) and isinstance(folder.get(key), str) and folder[key]:
                    folder[key] = str(current_paths([Path(folder[key])], moves).pop())
        if folders != self.settings.watch.folders:
            self.settings.watch.folders = folders
            save_settings(self.settings)
            self.watching.start(self.settings)
        self._save_state()
        # a renamed shortcut lost its cache under the old path: apply_report alone does not always rewrite it
        self.session.save_analysis_cache(self.session.loaded_fresh_origins())

    def do_fix(self, params: dict) -> dict:
        ids = params.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ApiError("invalid", "expected a list of action ids")
        with self.lock:
            self._check_free()
            if params.get("revision") != self.view.revision:
                raise ApiError("stale", "the list changed: check the actions again")
            if any(i not in self.view.actions for i in ids):
                raise ApiError("not_found", "this action is no longer proposed")
            actions = [a for a in map(self.view.actions.get, ids) if a.fixable]
            if len({a.category is ActionCategory.ALERTS for a in actions}) > 1:
                raise ApiError("invalid", "errors are fixed on their own")
            items = list(dict.fromkeys(i for a in actions for i in a.item_ids))
            if not items:
                return {"job": None}
            if actions[0].category is ActionCategory.ALERTS:
                return self._start("fix", "planning", lambda: self._fix_errors(items))
            return self._start("fix", "applying", lambda: self._apply(self.session.accepted_ids(only=items)))

    def _fix_errors(self, ids: list[str]) -> dict[str, Any]:
        """``MainWindow.fix_errors``: new names in the list, changed folders read again; no file is touched."""
        s = self.session
        repairs = {i.id: repair_of(i) for i in s.items if i.id in ids and i.status in ERROR_STATUSES}
        repairs = {i: r for i, r in repairs.items() if r is not None}
        stale = {i.origin for i in s.items if repairs.get(i.id) == REFRESH and i.origin in s.bookmarks}
        s.fix_errors(list(repairs))
        self._plan()
        if stale:
            self._verify([b for b in s.bookmarks if b in stale])
        return {"ok": True, "message": f"{_plural(len(repairs), 'error')} fixed in the list"}

    def do_cancel(self, params: dict) -> dict:
        with self.lock:
            # the new setting is saved already: the list must not keep the old names
            if self.job is not None and self.job["kind"] != "settings_save":
                self.cancel_event.set()
        return {}

    def do_undo(self, params: dict) -> dict:
        ident = params.get("id")
        with self.lock:
            self._check_free()
            record = next((r for r in self.history.records() if r.summary.id == ident), None)
            if record is None:
                raise ApiError("not_found", "unknown operation batch")
            batch = record.summary
            if (batch.kind in (KIND_UNDO, KIND_EMPTY_QUARANTINE) or batch.undone
                    or (batch.kind == KIND_CLEANUP and not self._undoable(record))):
                raise ApiError("invalid", "this batch cannot be undone")
            if not batch.complete and _files_are_moving():
                raise ApiError("busy", "this batch is still running: undo it once it is finished")
            return self._start("undo", "planning", lambda: self._undo(batch))

    def _undo(self, batch: BatchSummary) -> dict[str, Any]:
        s = self.session
        plan = self.history.build_undo_plan(batch.id, self.settings)  # once: it reads every journal
        if self.cancel_event.is_set():
            return {"cancelled": True, "message": "Cancelled"}
        if not plan.operations:
            return {"message": "Nothing to undo"}
        self.cleanup = None
        self._progress("undoing")
        s.invalidate_caches()
        report = execute(plan, self.settings, history=self.history, kind=KIND_UNDO, undo_of=batch.id,
                         cancel=self.cancel_event, progress=self._stepper("undoing"))
        if batch.kind != KIND_CLEANUP:  # a restored cleanup leaves the listed items as they are
            s.apply_report(report)
        self._follow(report)
        touched = [p for move in _done_moves(report) for p in move]
        paths = [b for b in s.bookmarks if any(p.is_relative_to(b) for p in touched)]
        if paths and not self._closing:
            self._keep_going()  # cancelling the undo must not also stop the reading
            self._verify(paths)
        return _outcome("Restored", report)

    def do_size_scan(self, params: dict) -> dict:
        with self.lock:
            self._check_free()
            paths = self._folders(params)
            if not paths:
                return {"job": None}
            return self._start("size_scan", "measuring", lambda: self._measure(paths))

    def _measure(self, paths: list[str]) -> dict[str, Any]:
        cancel = self.cancel_event
        total = 0
        details: list[str] = []
        for index, path in enumerate(paths, 1):
            if cancel.is_set():
                break
            self._progress("measuring", shortcut=path, shortcut_index=index, shortcut_count=len(paths))
            before = self.job["files"]

            def seen(count: int, current: str, before: int = before) -> None:
                self._progress("measuring", files=before + count, current=os.path.basename(current))

            result = self.session.library_index.index_shortcut(path, cancel=cancel, progress=seen)
            total += result.total_size
            if not result.complete and not result.cancelled:
                details.append(f"{path}: {result.status}")
        return {"ok": not cancel.is_set() and not details, "cancelled": cancel.is_set(), "details": details,
                "message": "Cancelled" if cancel.is_set() else f"Measured: {human_size(total)}"}

    def do_cleanup_scan(self, params: dict) -> dict:
        with self.lock:
            self._check_free()
            paths = self._folders(params)
            if not paths:
                return {"job": None}
            self.cleanup = None
            return self._start("cleanup_scan", "scanning", lambda: self._detect(paths))

    def _detect(self, paths: list[str]) -> dict[str, Any]:
        found: dict[str, tuple[int, ...]] = {}

        def note(path: Path) -> None:
            try:
                found[str(path)] = _signature(path)
            except OSError:
                pass  # no signature: never cleaned

        def seen(path: Path) -> None:
            note(path)
            self._progress("scanning", files=self.job["files"] + 1, current=path.name)

        # a shared folder given here is an explicit choice, as after the Mac's confirmation
        report = self.session.cleanup_detect(paths, cancel=self.cancel_event, on_path=seen, allow_volume_root=True)
        if report.cancelled:
            return {"cancelled": True, "message": "Cancelled"}
        for c in report.candidates:
            if c.is_dir:
                note(c.path)
            elif found.get(str(c.path), (0, 0, None))[2] != c.size:
                found.pop(str(c.path), None)
        answer, entries = cleanup_answer(time.time_ns() // 1_000_000, report, self.settings)
        self.cleanup = (answer, report, entries, found)
        return {"ok": True, "message": f"{_plural(len(entries), 'item')} can be cleaned"}

    def do_cleanup_run(self, params: dict) -> dict:
        action, ids = params.get("action"), params.get("entries")
        if action not in ("quarantine", "delete"):
            raise ApiError("invalid", "the action must be quarantine or delete")
        if action == "delete" and params.get("confirm") != "DELETE":
            raise ApiError("invalid", "a permanent deletion must be confirmed with DELETE")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ApiError("invalid", "expected a list of entry ids")
        with self.lock:
            self._check_free()
            if self.cleanup is None or params.get("id") != self.cleanup[0]["id"]:
                raise ApiError("stale", "the folders changed: look for junk files again")
            _answer, report, entries, found = self.cleanup
            if any(i not in entries for i in ids):
                raise ApiError("not_found", "unknown entry")
            if not ids:
                return {"job": None}
            quarantine = self.settings.cleanup.quarantine_dir_name
            for root in report.roots:
                _same_folder(str(root))
                if action == "quarantine" and os.path.islink(root / quarantine):
                    raise ApiError("forbidden_path", f"the quarantine folder of {root} is a link")
            selection = [entries[i] for i in ids]
            self.cleanup = None
            return self._start("cleanup_run", "cleaning", lambda: self._clean(report, selection, action, found))

    def _clean(self, report: Any, selection: list, action: str, found: dict) -> dict[str, Any]:
        s = self.session
        left: list[str] = []

        def untouched(path: Path) -> bool:
            why = _changed(path, found.get(str(path)))
            if why:
                left.append(f"{path.name}: {why}, left in place")
            return not why

        report.partial_confirmed = True  # the window shows partial_reason before it runs
        plan = build_cleanup_plan(report, [c for c in selection if untouched(c.path)], self.settings, action=action)

        def refuse(op: Any) -> str:
            """Looked at right before each file is handled, however long the batch is."""
            if action == "quarantine" and os.path.realpath(op.target.parent) != str(op.target.parent):
                return "the quarantine folder was replaced by a link, left in place"
            why = _changed(op.source, found.get(str(op.source)))
            return f"{why}, left in place" if why else ""

        result = None
        if plan.operations or plan.cleanup_dirs:
            result = execute(plan, self.settings, history=self.history, kind=KIND_CLEANUP,
                             cancel=self.cancel_event, progress=self._stepper("cleaning"), refuse=refuse)
            apply_execution(report, plan, result)
        if s.prune_missing():  # sidecars may have left: the groups are recomputed
            self._progress("analyzing")
            s.analyze(progress=self._stepper("analyzing"))
            s.save_analysis_cache(s.loaded_fresh_origins())
        self._plan()
        verb = "Deleted" if action == "delete" else "Quarantined"
        outcome = _outcome(verb, result) if result else {"ok": True, "message": f"{verb} nothing", "details": []}
        outcome["details"] = [*left, *outcome["details"]][:MAX_DETAILS]
        if left:
            outcome["message"] += f"; {_plural(len(left), 'changed item')} left in place"
        return outcome

    def do_quarantine_empty(self, params: dict) -> dict:
        roots = params.get("roots")
        if params.get("confirm") != "DELETE":
            raise ApiError("invalid", "emptying the quarantine must be confirmed with DELETE")
        if not isinstance(roots, list) or not all(isinstance(r, str) for r in roots):
            raise ApiError("invalid", "expected a list of roots")
        with self.lock:
            self._check_free()
            known = {str(q.root) for q in self._quarantines()}
            if any(r not in known for r in roots):
                raise ApiError("not_found", "this folder has no quarantine")
            if not roots:
                return {"job": None}
            for root in roots:
                _same_folder(root)
            return self._start("quarantine_empty", "cleaning", lambda: self._empty(list(dict.fromkeys(roots))))

    def _empty(self, roots: list[str]) -> dict[str, Any]:
        files = size = failed = 0
        for index, root in enumerate(roots, 1):
            if self.cancel_event.is_set():
                break
            self._progress("cleaning", done=index - 1, total=len(roots), current=Path(root).name)
            _same_folder(root)
            listing, result = self.session.empty_quarantine(root, self.history)
            files += len(listing.files)
            size += listing.total_size
            failed += result.summary()["failed"] if result else 0
        return {"ok": not failed, "cancelled": self.cancel_event.is_set(),
                "message": f"Quarantine emptied: {_plural(files, 'file')}, {human_size(size)}; {failed} failed"}

    def do_watch_save(self, params: dict) -> dict:
        folders = params.get("folders")
        if not isinstance(folders, list) or not all(isinstance(f, dict) for f in folders):
            raise ApiError("invalid", "folders must be a list")
        clean: list[dict] = []
        errors: list[str] = []
        for raw in folders:
            folder = {k: raw[k] for k in _WATCH_KEYS if k in raw}
            for key in ("path", "destination"):
                if key == "path" or folder.get(key):
                    try:
                        folder[key] = str(safe_folder(folder.get(key)))
                    except ApiError as exc:
                        errors.append(exc.message)
            clean.append(folder)
        if errors:
            raise ApiError("invalid", "; ".join(errors))
        with self.lock:
            self._check_free()  # a running job rewrites the watched folders it renames
            self._set_watched(clean)
        return self.do_watch({})

    def do_watch_retry(self, params: dict) -> dict:
        return self._requeue(watch.retry, params)

    def do_watch_accept(self, params: dict) -> dict:
        return self._requeue(watch.accept, params)

    @staticmethod
    def _requeue(action: Callable[[str], None], params: dict) -> dict:
        try:
            action(str(params.get("id")))
        except watch.WatchError as exc:
            raise ApiError("invalid", str(exc)) from None
        return {}

    def do_watch_pause(self, params: dict) -> dict:
        if not isinstance(params.get("value"), bool):
            raise ApiError("invalid", "value must be true or false")
        watch.set_paused(params["value"])
        return {}

    def do_settings_save(self, params: dict) -> dict:
        values, token = params.get("values", {}), params.get("token")
        if not isinstance(values, dict) or not (token is None or isinstance(token, str)):
            raise ApiError("invalid", "expected values and an optional token")
        with self.lock:
            self._check_free()
            settings = copy.deepcopy(self.settings)
            # the preset first: an explicit word separator sent with it wins
            for key, value in sorted(values.items(), key=lambda kv: kv[0] != "preset"):
                if key == "preset" and isinstance(value, str) and value in PRESETS:
                    apply_preset(settings, value)
                elif key == "language" and isinstance(value, str) and _LANGUAGE.fullmatch(value):
                    settings.metadata.language = value
                elif (key == "colon_replacement" and isinstance(value, str) and len(value) <= 10
                        and value.isprintable() and not _BAD_COLON & set(value)):
                    settings.clean.colon_replacement = value
                elif key in _SETTINGS and (
                        isinstance(value, bool) if _SETTINGS[key][2] is None
                        else value in [c[0] for c in _SETTINGS[key][2]]):
                    setattr(getattr(settings, _SETTINGS[key][0]), _SETTINGS[key][1], value)
                else:
                    raise ApiError("invalid", f"invalid setting: {key}")
            sections = ("naming", "clean", "collections", "metadata")
            changed = token is not None or any(
                getattr(settings, n) != getattr(self.settings, n) for n in sections)
            if token is not None:
                save_tmdb_token(token)
            save_settings(settings)
            previous, self.session.settings = self.settings, settings
            self.watching.start(settings)
            if changed or settings.cleanup != previous.cleanup:
                self.cleanup = None
            if not changed or not self.session.items:
                self._publish()
                return {"job": None}
            return self._start("settings_save", "analyzing", self._reanalyze)

    def _reanalyze(self) -> dict[str, Any]:
        s = self.session
        self._progress("analyzing")
        done = s.analyze(cancel=self.cancel_event, progress=self._stepper("analyzing"))
        if done:
            self._lookup()
            s.stale_origins.clear()
            s.save_analysis_cache(s.loaded_fresh_origins())
        self._plan()
        return {"ok": done, "cancelled": not done,
                "message": "Settings saved" if done else "Settings saved; the analysis was cancelled"}
