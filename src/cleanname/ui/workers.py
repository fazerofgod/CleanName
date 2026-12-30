"""Background tasks: a QObject living in a QThread (add, re-analyse, verify, apply, undo)."""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, Qt, QThread, QTimer, Signal, Slot

from cleanname.core import volume_state, volumes
from cleanname.core import tmdb
from cleanname.core.cleanup import CleanupReport, quarantine_roots, list_quarantine
from cleanname.core.history import HistoryStore
from cleanname.core.library_index import IndexResult, FolderIndex
from cleanname.core.models import FileRole, MediaItem
from cleanname.core.planner import PlanCancelled
from cleanname.core.progressive import PROGRESSIVE_MIN_ITEMS
from cleanname.core.session import STAGE_SAVING, STAGE_UPDATING, RowNode, Session, is_pending_batch

log = logging.getLogger(__name__)

PHASE_SCAN = "Scanning"
PHASE_ANALYZE = "Analyzing"
PHASE_PREVIEW = "Previewing"  # the streamed preview of a first listing (a phase of its own, before the main pass)
PHASE_VERIFY = "Refreshing"
PHASE_APPLY = "Renaming"
PHASE_UNDO = "Undoing"
PHASE_CLEANUP = "Cleaning"
PHASE_SAVING = STAGE_SAVING  # "Saving cache"
PHASE_UPDATING = STAGE_UPDATING  # "Updating list"
_PROGRESS_INTERVAL = 0.05
_INDEX_PROGRESS_INTERVAL = 0.1
_FLUSH_INTERVAL = 0.1  # names scanned are sent to the UI in batches at this pace
_PARTIAL_INTERVAL = 0.5  # analysed chunks are sent to the UI at most this often


@dataclass(slots=True)
class ScanActivity:
    """Batch of scanned names with the cumulative counters (sent to the UI thread)."""

    entries: list[tuple[str, bool]] = field(default_factory=list)
    folders: int = 0
    files: int = 0
    media: int = 0
    path: str = ""


EDIT_CONTENT = "content"
EDIT_RESET_NAMES = "reset_names"
EDIT_FIX = "fix"
EDIT_REMOVE = "remove"
EDIT_CLEAR_DROPS = "clear_drops"


@dataclass(slots=True)
class EditResult:
    """Outcome of a background edit: the rows to repaint and the new rows of the tree."""

    kind: str
    ids: list[str]  # items to repaint (changed ones and the requested ones)
    rows: list[RowNode]  # session.tree() after the edit (computed once, off the UI thread)
    seconds: float = 0.0
    changed: list[str] = field(default_factory=list)  # EDIT_FIX: the items that got a new name


def _user_task(fn):
    """A worker slot started by a user request: it is no longer waiting once it runs."""
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        self._user_done()
        return fn(self, *args, **kwargs)
    return wrapper


class AnalysisWorker(QObject):
    """Runs session tasks off the UI thread.

    Call the task methods from the UI thread; results come back through signals. The worker
    never touches the disk itself: renames go through ``Session.apply`` (the executor).

    Content-type changes: every write to the session stays on this thread, in call order (the
    queued signals are a FIFO command queue). A change is applied at once and cheaply
    (:meth:`set_content_type`: the group is re-analysed locally, the plan is NOT rebuilt) and the
    UI repaints the row from ``type_applied``. The full plan (disk conflicts, Apply count) is
    rebuilt by :meth:`refresh_plan_later` once the UI has been quiet for a while. A request carries
    a generation number; :meth:`note_change` (called from the UI thread at every change) makes a
    running or queued request of an older generation stop at the next operation, so the queue never
    waits for a slow plan on a network volume.
    """

    progress = Signal(int, int, str)
    scan_activity = Signal(object)  # ScanActivity (batched every ~100 ms)
    scan_finished = Signal(object)  # ScanResult of an add (before the analysis)
    #: streaming (origin or None for a drop, rows): immutable snapshots built here, never session items
    partial_rows = Signal(object, object)
    verify_finished = Signal(object)  # VerifyResult
    apply_finished = Signal(object)  # ExecutionReport
    auto_cleanup_finished = Signal(object)  # (CleanupReport, ExecutionReport | None), before the renames
    undo_finished = Signal(object)  # ExecutionReport | None
    edit_finished = Signal(object)  # EditResult (reset names, remove)
    type_applied = Signal(object)  # EditResult of a content-type change (plan not rebuilt yet)
    cache_loaded = Signal(object)  # list[str]: shortcuts listed from the cache
    delta_applied = Signal(object)  # list[str]: shortcuts updated from a diff
    added_filled = Signal(object)  # list[str]: shortcuts whose creation dates were backfilled
    cache_pruned = Signal(int)  # shortcuts dropped from the cache at launch
    plan_ready = Signal(int)  # generation of a finished full plan (stale ones are never reported)
    finished = Signal(bool)  # cancelled
    failed = Signal(str)

    _request_add = Signal(object, bool, object)
    _request_reanalyze = Signal()
    _request_lookup = Signal()
    lookup_finished = Signal(object)  # tmdb.LookupReport
    _request_verify = Signal(object)
    _request_apply = Signal(object, object, object)
    _request_undo = Signal(object)
    _request_undo_batch = Signal(object, str)
    _request_edit = Signal(str, object, object)
    _request_type = Signal(object, object)
    _request_name = Signal(str, object)
    _request_naming = Signal(object, object)
    _request_plan = Signal(int)
    _request_cache = Signal(object, bool)
    _request_save_cache = Signal(object)  # origins still to save (None: all the loaded ones)
    _request_delta = Signal(object)
    _request_backfill = Signal(object, object)  # shortcuts, remaining work (None: not started)
    _request_prune = Signal(object)
    _request_prune_missing = Signal()

    def __init__(self, session: Session, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._cancel = threading.Event()
        self._stopping = threading.Event()  # set once, at shutdown: every pass gives up at its next check
        self._last_emit = 0.0
        self._buffer = ScanActivity()
        self._last_flush = 0.0
        self._phase = ""
        self._drop_paths: list[Path] = []  # dropped paths of the running add (not yet in the session)
        self._partial_buffer: list[RowNode] = []  # analysed rows waiting for the next send
        self._partial_sent = 0.0
        self._batch_count = 0  # scan batches streamed by the running task
        self.prebuilt_rows: list[RowNode] | None = None  # set by a task before ``finished``
        self._plan_stale_after = False  # set by a task before ``finished``: its plan check is still to do
        self._pending_user = 0  # user requests posted and not started yet (hidden jobs give way to them)
        self._pending_lock = threading.Lock()
        self._plan_origins: frozenset | None = None  # origins the next plan check must probe (None: all)
        self._plan_origins_after: frozenset | None = None  # same, for the check a finished task leaves
        self._latest_gen = 0  # newest plan generation wanted (written by the UI thread, read here)
        self._request_add.connect(self._run_add)
        self._request_reanalyze.connect(self._run_reanalyze)
        self._request_lookup.connect(self._run_lookup)
        self._request_verify.connect(self._run_verify)
        self._request_apply.connect(self._run_apply)
        self._request_undo.connect(self._run_undo)
        self._request_undo_batch.connect(self._run_undo_batch)
        self._request_edit.connect(self._run_edit)
        self._request_type.connect(self._run_type)
        self._request_name.connect(self._run_name)
        self._request_naming.connect(self._run_naming)
        self._request_plan.connect(self._run_plan)
        self._request_cache.connect(self._run_cache)
        # hidden jobs re-enqueue themselves from the worker thread: always through the queue
        self._request_save_cache.connect(self._run_save_cache, Qt.ConnectionType.QueuedConnection)
        self._request_delta.connect(self._run_delta)
        self._request_backfill.connect(self._run_backfill, Qt.ConnectionType.QueuedConnection)
        self._request_prune.connect(self._run_prune)
        self._request_prune_missing.connect(self._run_prune_missing)

    # -- user requests in the queue ----------------------------------------------------------
    def _post(self, signal, *args) -> None:
        """Queue a user request (counted until its slot starts: see :meth:`user_waiting`)."""
        with self._pending_lock:
            self._pending_user += 1
        signal.emit(*args)

    def _user_done(self) -> None:
        with self._pending_lock:
            self._pending_user = max(0, self._pending_user - 1)

    def user_waiting(self) -> bool:
        """A user request (add, apply, edit, verify...) waits in the queue: hidden jobs give way."""
        return self._pending_user > 0

    # -- UI-thread API -----------------------------------------------------------------------
    def add_paths(self, paths: list[Path], allow_exceed_limit: bool = False,
                  origins: dict[Path, str] | None = None) -> None:
        """Add ``paths``; ``origins`` maps a path to the shortcut it was found in (default: a drop)."""
        self._cancel.clear()
        self._post(self._request_add, list(paths), allow_exceed_limit, dict(origins) if origins else None)

    def reanalyze(self) -> None:
        self._cancel.clear()
        self._post(self._request_reanalyze, )

    def look_up_online(self) -> None:
        """Fill the online metadata cache for the list, then analyse it again."""
        self._cancel.clear()
        self._post(self._request_lookup)

    def verify(self, bookmarks: list[str] | None = None) -> None:
        """Verify ``bookmarks`` (None: all of them)."""
        self._cancel.clear()
        self._post(self._request_verify, None if bookmarks is None else list(bookmarks))

    def load_cache(self, shortcuts: list[str], allow_stale: bool = False) -> None:
        """List the cached content of shortcuts (no parsing); ``allow_stale``: also a cache written
        under another configuration (the session records which ones)."""
        self._cancel.clear()
        self._post(self._request_cache, list(shortcuts), allow_stale)

    def save_cache_later(self) -> None:
        """Write the analysis cache of the loaded shortcuts once the queued edits are done, so that the
        next launch finds a cache valid for the current settings (queued: not a task)."""
        self._request_save_cache.emit(None)

    def backfill_added(self, shortcuts: list[str]) -> None:
        """Queued (not a task): read the creation date of the cached files that lack it, on the
        shortcuts known to be reachable, re-save their cache, then emit :attr:`added_filled`."""
        self._request_backfill.emit(list(shortcuts), None)

    def prune_cache(self, keep: list[str]) -> None:
        """Queued (not a task): drop from the analysis cache every shortcut not in ``keep``."""
        self._request_prune.emit(list(keep))

    def prune_missing(self) -> None:
        """Drop the items whose file left the disk (one ``lexists`` each: never on the UI thread),
        then end like any task (``finished``: the rows are rebuilt, the plan is checked)."""
        self._cancel.clear()
        self._post(self._request_prune_missing, )

    def apply_deltas(self, deltas: list) -> None:
        """Update shortcuts from (shortcut, CacheDiff) pairs: only additions and changes are analysed."""
        self._cancel.clear()
        self._post(self._request_delta, list(deltas))

    def apply(self, history: HistoryStore, item_filter: Callable[[MediaItem], bool] | None = None,
              cleanup_roots: list[Path] | None = None) -> None:
        """Apply (only the items accepted by ``item_filter``; the automatic cleanup on ``cleanup_roots``)."""
        self._cancel.clear()
        self._post(self._request_apply, history, item_filter, cleanup_roots)

    def undo(self, history: HistoryStore) -> None:
        self._cancel.clear()
        self._post(self._request_undo, history)

    def undo_batch(self, history: HistoryStore, batch_id: str) -> None:
        self._cancel.clear()
        self._post(self._request_undo_batch, history, batch_id)

    def note_change(self, generation: int) -> None:
        """The UI changed something: plan requests of an older generation are obsolete (thread-safe)."""
        self._latest_gen = generation

    def set_content_type(self, ids: list[str], key: str | None) -> None:
        """Set the content type of ``ids`` and re-analyse their groups (no plan rebuild), queued."""
        self._post(self._request_type, list(ids), key)

    def set_user_name(self, item_id: str, name: str | None) -> None:
        """Re-analyse the group of an item whose name the user typed (the row already shows it), queued."""
        self._post(self._request_name, item_id, name)

    def apply_naming(self, naming: object, word_separator: str | None = None) -> None:
        """Use ``naming`` in memory (live preview, not saved) and re-propose all targets, queued."""
        self._post(self._request_naming, naming, word_separator)

    def refresh_plan_later(self, generation: int, origins: frozenset | set | None = None) -> None:
        """Rebuild the plan unless a newer change arrives first; ``plan_ready`` reports it.

        ``origins``: only these origins (None = drops) are probed on disk, the others reuse their
        previous plan; None: every origin. The caller passes the union of what changed since the last
        plan that completed.
        """
        self._plan_origins = None if origins is None else frozenset(origins)
        self._request_plan.emit(generation)

    def reset_names(self, ids: list[str]) -> None:
        """Forget the manual name of ``ids``."""
        self._post(self._request_edit, EDIT_RESET_NAMES, list(ids), None)

    def fix_errors(self, ids: list[str]) -> None:
        """Solve the errors of ``ids`` the app can solve (names in the list, nothing on disk)."""
        self._post(self._request_edit, EDIT_FIX, list(ids), None)

    def remove(self, ids: list[str]) -> None:
        """Take ``ids`` (and their sidecars) out of the list."""
        self._post(self._request_edit, EDIT_REMOVE, list(ids), None)

    def clear_drops(self) -> None:
        """Empty the Drops list (shortcut items stay in their shortcut)."""
        self._post(self._request_edit, EDIT_CLEAR_DROPS, [], None)

    def cancel(self) -> None:
        """Request cancellation of the running task (thread-safe)."""
        self._cancel.set()

    def abort(self) -> None:
        """Shutdown: cancel the running task and make every plan check / later task give up at once."""
        self._stopping.set()
        self._cancel.set()

    # -- scan tracking (worker thread) -------------------------------------------------------
    def _reset_activity(self) -> None:
        self._buffer = ScanActivity()
        self._phase = ""
        self._last_flush = time.monotonic()

    def _analyze_progress(self, done: int, total: int) -> None:
        self._phase = PHASE_ANALYZE
        self._emit_progress(done, total, PHASE_ANALYZE)

    def _preview_progress(self, done: int, total: int) -> None:
        """Progress of the streamed preview: its own phase, so the main pass starts a new bar."""
        self._phase = PHASE_PREVIEW
        self._emit_progress(done, total, PHASE_PREVIEW)

    def _save_loaded_caches(self) -> None:
        """Re-save the cache of the loaded shortcuts (offline and stale ones are skipped by the session)."""
        self.session.save_analysis_cache(self.session.loaded_fresh_origins())

    def _emit_stage(self, stage: str) -> None:
        """A named step without a count ("Saving cache…"): shown at once, replaces any percentage."""
        self._phase = stage
        self._emit_progress(0, 0, stage, force=True)

    def _on_path(self, path: Path, is_dir: bool) -> None:
        if self._phase != PHASE_SCAN:
            self._phase = PHASE_SCAN
            self._emit_progress(0, 0, PHASE_SCAN, force=True)
        buf = self._buffer
        buf.entries.append((path.name or str(path), is_dir))
        buf.path = str(path)
        if is_dir:
            buf.folders += 1
        else:
            buf.files += 1
            self._emit_progress(buf.files, 0, PHASE_SCAN)  # "Scanning… N files" in the footer
        self._flush_activity()

    def _on_verify_path(self, path: Path, is_dir: bool) -> None:
        """Verify scan tracking: the footer reads "Refreshing… N folders · M files", refreshed every ~0.1 s."""
        if self._phase != PHASE_VERIFY:
            self._phase = PHASE_VERIFY
            self._emit_progress(0, 0, PHASE_VERIFY, force=True)
        buf = self._buffer
        buf.entries.append((path.name or str(path), is_dir))
        buf.path = str(path)
        if is_dir:
            buf.folders += 1
        else:
            buf.files += 1
        now = time.monotonic()
        if now - self._last_flush >= _FLUSH_INTERVAL:
            self._flush_activity(force=True)  # the counters first: the footer text reads them
            self._emit_progress(buf.files, 0, PHASE_VERIFY, force=True)

    def _on_batch(self, origin: str | None, items: list[MediaItem]) -> None:
        """Scan batch (streaming): the new files are listed at once as "Analyzing…" rows."""
        rows = self.session.pending_rows(items, origin, self._drop_paths)
        if rows:
            self._batch_count += 1
            self.partial_rows.emit(origin, rows)

    def _stream_added(self, items: list[MediaItem], paths: list[Path], origins: object) -> bool:
        """Phase 2 of an add: analyse the new items chunk by chunk (previews only); False if cancelled.

        A drop always goes through it (its "Analyzing…" row first, then its analysed row, never a reset);
        a bigger scan of a shortcut only when it was streamed or is large.
        """
        drop = any(i.origin is None for i in items)
        if not (drop or self._batch_count or len(items) >= PROGRESSIVE_MIN_ITEMS):
            return True
        known = origins if isinstance(origins, dict) else {}
        absolute = [Path(p).expanduser().absolute() for p in paths]
        files = {i.source for i in items if not i.is_dir}  # known not to be folders: no stat
        by_origin: dict[str | None, list[MediaItem]] = {}
        for item in items:
            by_origin.setdefault(item.origin, []).append(item)
        for origin, group in by_origin.items():
            bases = [p for p in absolute if p not in files and p.is_dir() and known.get(p) == origin]
            if not self.session.stream_analysis(
                    group, bases, origin=origin, on_partial=self._stream_partial, cancel=self._cancel,
                    progress=self._preview_progress, siblings_cache=self.session._siblings):
                return False
        return True

    def _stream_partial_or_batch(self, origin: str | None, rows: list[RowNode], flush: bool) -> None:
        """Session callback of a verify: "Analyzing…" rows go out at once, analysed ones are throttled."""
        if rows and is_pending_batch(rows):
            self.partial_rows.emit(origin, rows)
        else:
            self._stream_partial(origin, rows, flush)

    def _stream_partial(self, origin: str | None, rows: list[RowNode], flush: bool) -> None:
        """Analysed chunks (streaming): sent together at most every 0.5 s; ``flush`` sends the rest."""
        self._partial_buffer.extend(rows)
        now = time.monotonic()
        if self._partial_buffer and (flush or now - self._partial_sent >= _PARTIAL_INTERVAL):
            batch, self._partial_buffer = self._partial_buffer, []
            self._partial_sent = now
            self.partial_rows.emit(origin, batch)

    def _on_item(self, item: MediaItem) -> None:
        if item.role is FileRole.VIDEO and not item.is_dir:
            self._buffer.media += 1
        self._flush_activity()

    def _flush_activity(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_flush >= _FLUSH_INTERVAL:
            self._last_flush = now
            buf = self._buffer
            self.scan_activity.emit(ScanActivity(buf.entries, buf.folders, buf.files, buf.media, buf.path))
            buf.entries = []

    # -- helpers -----------------------------------------------------------------------------
    def _emit_progress(self, done: int, total: int, phase: str, *, force: bool = False) -> None:
        now = time.monotonic()
        complete = total > 0 and done >= total  # the end of a phase is never throttled away
        if force or complete or now - self._last_emit >= _PROGRESS_INTERVAL:
            self._last_emit = now
            self.progress.emit(done, total, phase)

    def _fail(self, what: str, exc: Exception) -> None:
        log.exception("%s failed", what)
        self.failed.emit(f"{what} failed ({type(exc).__name__}): {exc}")
        self.finished.emit(False)

    # -- tasks (run in the worker thread) ----------------------------------------------------
    @Slot(object, bool, object)
    @_user_task
    def _run_add(self, paths: list[Path], allow_exceed_limit: bool, origins: object) -> None:
        session = self.session
        try:
            self._reset_activity()
            self._batch_count = 0
            self._drop_paths = [p for p in paths if not (origins if isinstance(origins, dict) else {}).get(p)]
            self._emit_progress(0, 0, PHASE_SCAN, force=True)
            before = {i.id for i in session.items}
            previous_paths = list(session.input_paths)
            result = session.add_paths(
                paths, cancel=self._cancel, allow_exceed_limit=allow_exceed_limit,
                progress=lambda n: self._emit_progress(n, 0, PHASE_SCAN), on_path=self._on_path,
                origins=origins if isinstance(origins, dict) else None, on_batch=self._on_batch)
            self._flush_activity(force=True)
            self.scan_finished.emit(result)
            if result.limit_exceeded and not allow_exceed_limit:
                self._finish(False)  # nothing was added: the UI may ask and retry
                return
            if self._cancel.is_set() or not (result.items or result.pinned_ids):
                self._rollback(before, previous_paths, result.pinned_ids)
                self._finish(self._cancel.is_set())
                return
            if not result.items:  # only re-listed shortcut items, now pinned to Drops: nothing to analyse
                self._finish(False)
                return
            if not self._batch_count:  # a small drop: its "Analyzing…" rows appear right after the scan
                for origin, group in self._group_by_origin(result.items).items():
                    if origin is None:
                        self._on_batch(origin, group)
            scope, whole = self._analysis_scope(paths, origins, result.items)
            self._emit_progress(0, 2 * len(scope), PHASE_ANALYZE, force=True)
            self._buffer.media = 0
            self._phase = PHASE_ANALYZE
            ok = self._stream_added(result.items, paths, origins)
            if ok and whole:  # a loaded shortcut is nested in an added path (or contains it)
                ok = session.analyze(cancel=self._cancel, on_item=self._on_item,
                                     progress=self._analyze_progress)
            elif ok:  # only the items that can group with the new ones; the rest of the list is untouched
                ok = session.analyze_subset(scope, siblings_cache=session._siblings, cancel=self._cancel,
                                            progress=self._analyze_progress, on_item=self._on_item)
            self._flush_activity(force=True)
            if not ok:  # cancelled: roll the addition back
                self._rollback(before, previous_paths, result.pinned_ids)
            else:
                self._emit_progress(0, 0, PHASE_UPDATING, force=True)
            # the plan is checked later, in the background, for the origins that received something
            self._finish(not ok, plan_stale=ok,
                         plan_origins={i.origin for i in [*result.items, *scope]})
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The analysis", exc)

    @staticmethod
    def _group_by_origin(items: list[MediaItem]) -> dict[str | None, list[MediaItem]]:
        groups: dict[str | None, list[MediaItem]] = {}
        for item in items:
            groups.setdefault(item.origin, []).append(item)
        return groups

    def _analysis_scope(self, paths: list[Path], origins: object,
                        new_items: list[MediaItem] | None = None) -> tuple[list[MediaItem], bool]:
        """(items to analyse after an add, whether it must be the whole session).

        A drop is analysed with the earlier drops that can group with it (same ``scope_root`` or same
        parent folder as a new item; the others are left alone); paths found in shortcuts with
        the items of those shortcuts. The whole session is analysed only when a loaded shortcut is
        nested inside an added path or contains it (its items could group across the boundary).
        """
        known = origins if isinstance(origins, dict) else {}
        wanted: set[str | None] = {known.get(p) for p in paths}
        for path in paths:
            for loaded in self.session.loaded_origins:
                if loaded == known.get(path):
                    continue  # the shortcut the path was found in
                base = Path(loaded)
                if base.is_relative_to(path) or path.is_relative_to(base):
                    return list(self.session.items), True
        if None in wanted and new_items is not None:
            fresh = {i.id for i in new_items}
            news = [i for i in new_items if i.origin is None]
            roots = {i.scope_root for i in news if i.scope_root is not None}
            parents = {i.source.parent for i in news}
            return [i for i in self.session.items
                    if i.id in fresh or (i.origin in wanted and (
                        i.origin is not None or i.scope_root in roots or i.source.parent in parents
                        or i.source.parent in roots))], False
        return [i for i in self.session.items if i.origin in wanted], False

    def _finish(self, cancelled: bool, *, plan_stale: bool = False,
                plan_origins: set | frozenset | None = None) -> None:
        """End a task: the rows of the list are built here, off the UI thread, for ``model.reset``.

        ``plan_stale``: the task changed the items without checking the plan; the window starts the
        deferred plan check (:meth:`take_plan_stale`); ``plan_origins``: the origins it changed (None: all).
        """
        self._plan_stale_after = plan_stale
        self._plan_origins_after = None if plan_origins is None else frozenset(plan_origins)
        try:
            self.prebuilt_rows = self.session.tree()
        except Exception:  # noqa: BLE001 - the UI rebuilds them itself
            log.exception("tree build failed")
            self.prebuilt_rows = None
        self.finished.emit(cancelled)

    def take_plan_stale(self) -> bool:
        """Did the last task leave the plan to be checked (UI thread, after ``finished``)?"""
        stale, self._plan_stale_after = self._plan_stale_after, False
        return stale

    def take_plan_origins(self) -> frozenset | None:
        """Origins changed by the last task whose plan check is deferred (None: all of them)."""
        origins, self._plan_origins_after = self._plan_origins_after, None
        return origins

    def take_prebuilt_rows(self) -> list[RowNode] | None:
        """Rows built by the last task (UI thread, after ``finished``); None when there are none."""
        rows, self.prebuilt_rows = self.prebuilt_rows, None
        return rows

    def _rollback(self, before: set[str], previous_paths: list[Path], pinned: list[str] = ()) -> None:
        self.session.drop_pins.difference_update(pinned)
        self.session.remove([i.id for i in self.session.items if i.id not in before])
        self.session.input_paths = previous_paths

    @Slot()
    @_user_task
    def _run_reanalyze(self) -> None:
        try:
            self._emit_progress(0, len(self.session.items), PHASE_ANALYZE, force=True)
            ok = self.session.analyze(
                cancel=self._cancel, progress=lambda d, t: self._emit_progress(d, t, PHASE_ANALYZE))
            if ok:  # settings changed: the next launch must find a cache valid for them
                self._emit_stage(PHASE_SAVING)
                self._save_loaded_caches()
            self._finish(not ok, plan_stale=True)  # cancelled: a mix of old and new proposals
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The analysis", exc)

    @Slot()
    @_user_task
    def _run_lookup(self) -> None:
        try:
            phase = "Looking up online"
            self._emit_progress(0, 0, phase, force=True)
            report = tmdb.lookup(self.session.items, self.session.settings, cancel=self._cancel,
                                 progress=lambda d, t: self._emit_progress(d, t, phase))
            self.lookup_finished.emit(report)
            ok = not self._cancel.is_set() and self.session.analyze(
                cancel=self._cancel, progress=lambda d, t: self._emit_progress(d, t, PHASE_ANALYZE))
            if ok:
                self._emit_stage(PHASE_SAVING)
                self._save_loaded_caches()
            self._finish(not ok, plan_stale=True)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The online lookup", exc)

    BACKFILL_CHUNK = 200  # files probed between two looks at the queue

    @Slot(object, object)
    def _run_backfill(self, shortcuts: list[str], state: object = None) -> None:
        """Probe the creation dates by chunks; a user request waiting in the queue goes first (this job
        goes back to the end of the queue with what is left)."""
        try:
            if self._stopping.is_set():
                return
            session = self.session
            if state is None:
                ready, targets = session.backfill_plan(shortcuts)
            else:
                ready, targets = state
            if not ready:
                return
            while targets:
                if self._stopping.is_set():
                    return
                if self.user_waiting():
                    self._request_backfill.emit(shortcuts, (ready, targets))
                    return
                chunk, targets = targets[:self.BACKFILL_CHUNK], targets[self.BACKFILL_CHUNK:]
                session.backfill_probe(chunk, self._stopping)
            done = session.backfill_complete(ready)
            if done:
                self.added_filled.emit(done)
        except Exception:  # noqa: BLE001 - the column stays empty for those rows, nothing else
            log.exception("creation-date backfill failed")

    @Slot(object)
    def _run_prune(self, keep: list[str]) -> None:
        try:
            if self._stopping.is_set():
                return
            self.cache_pruned.emit(self.session.analysis_cache.prune(keep))
        except Exception:  # noqa: BLE001 - an unpruned cache only costs disk space
            log.exception("analysis cache prune failed")

    @Slot()
    @_user_task
    def _run_prune_missing(self) -> None:
        try:
            if self.session.prune_missing():
                self.session.analyze(cancel=self._cancel)  # sidecars may have left: groups are recomputed
            self._finish(False, plan_stale=True)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The refresh", exc)

    @Slot(str, object, object)
    @_user_task
    def _run_edit(self, kind: str, ids: list[str], value: str | None) -> None:
        try:
            started = time.perf_counter()
            session = self.session
            changed: list[MediaItem] = []
            wanted = set(ids)
            origins = {i.origin for i in session.items if i.id in wanted}  # before a removal
            if kind == EDIT_CLEAR_DROPS:
                origins = {None}
            if kind == EDIT_CONTENT:
                changed = session.set_content_types(ids, value)
            elif kind == EDIT_RESET_NAMES:
                seen: dict[str, MediaItem] = {}
                for item_id in ids:
                    for item in session.set_user_name(item_id, None):
                        seen[item.id] = item
                changed = list(seen.values())
            elif kind == EDIT_FIX:
                changed = session.fix_errors(ids)
            elif kind == EDIT_REMOVE:
                session.remove(ids)
                if not session.items:
                    session.clear()
            elif kind == EDIT_CLEAR_DROPS:
                session.clear_drops()
            origins.update(i.origin for i in changed)
            session.refresh_plan(origins=origins)  # the other origins keep their plan
            rows = session.tree()
            removal = kind in (EDIT_REMOVE, EDIT_CLEAR_DROPS)
            touched = [] if removal else list(dict.fromkeys([*ids, *(i.id for i in changed)]))
            elapsed = time.perf_counter() - started
            log.debug("edit %s on %d item(s): %.1f ms", kind, len(ids), elapsed * 1000)
            if kind == EDIT_FIX:
                known = session.item_map()
                touched = [i for i in touched if i in known]
            self.edit_finished.emit(EditResult(kind, touched, rows, elapsed, [i.id for i in changed]))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The edit", exc)

    @Slot(object, object)
    @_user_task
    def _run_type(self, ids: list[str], value: str | None) -> None:
        try:
            started = time.perf_counter()
            changed = self.session.set_content_types(ids, value)
            rows = self.session.tree()
            touched = list(dict.fromkeys([*ids, *(i.id for i in changed)]))
            elapsed = time.perf_counter() - started
            log.debug("type change on %d item(s): %.1f ms", len(ids), elapsed * 1000)
            self.type_applied.emit(EditResult(EDIT_CONTENT, touched, rows, elapsed))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The content type change", exc)

    @Slot(str, object)
    @_user_task
    def _run_name(self, item_id: str, name: str | None) -> None:
        try:
            started = time.perf_counter()
            changed = self.session.set_user_name(item_id, name)
            rows = self.session.tree()
            touched = list(dict.fromkeys([item_id, *(i.id for i in changed)]))
            elapsed = time.perf_counter() - started
            log.debug("name edit on 1 item: %.1f ms", elapsed * 1000)
            self.type_applied.emit(EditResult(EDIT_CONTENT, touched, rows, elapsed))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The rename", exc)

    @Slot(object, object)
    @_user_task
    def _run_naming(self, naming: object, word_separator: str | None) -> None:
        try:
            started = time.perf_counter()
            ids = self.session.apply_naming(naming, word_separator)  # type: ignore[arg-type]
            rows = self.session.tree()
            elapsed = time.perf_counter() - started
            log.debug("naming preview on %d item(s): %.1f ms", len(ids), elapsed * 1000)
            self.type_applied.emit(EditResult(EDIT_CONTENT, ids, rows, elapsed))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The naming format", exc)

    @Slot(int)
    def _run_plan(self, generation: int) -> None:
        def obsolete() -> bool:
            return generation != self._latest_gen or self._stopping.is_set()

        try:
            if obsolete():
                return
            self.session.refresh_plan(cancel=obsolete, origins=self._plan_origins)
            if not obsolete():
                self.plan_ready.emit(generation)
        except PlanCancelled:
            log.debug("plan refresh %d abandoned (a newer change arrived)", generation)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The plan check", exc)

    @Slot(object)
    def _run_save_cache(self, remaining: object = None) -> None:
        """Save the cache of the loaded shortcuts one by one; a user request waiting goes first."""
        try:
            todo = list(remaining) if remaining is not None else list(self.session.loaded_fresh_origins())
            while todo and not self._stopping.is_set():
                if self.user_waiting():
                    self._request_save_cache.emit(todo)
                    return
                self.session.save_analysis_cache([todo.pop(0)])
        except Exception:  # noqa: BLE001 - a cache that is not refreshed is rebuilt by the next verify
            log.exception("analysis cache refresh failed")

    @Slot(object, bool)
    @_user_task
    def _run_cache(self, shortcuts: list[str], allow_stale: bool = False) -> None:
        try:
            loaded = (self.session.load_cached(shortcuts, allow_stale=True) if allow_stale
                      else self.session.load_cached(shortcuts))
            self.cache_loaded.emit(loaded)
            self._finish(False, plan_stale=bool(loaded))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Loading the cache", exc)

    @Slot(object)
    @_user_task
    def _run_delta(self, deltas: list) -> None:
        try:
            done: list[str] = []
            for shortcut, diff in deltas:
                if self._cancel.is_set():
                    break
                if self.session.apply_cache_diff(shortcut, diff, cancel=self._cancel):
                    done.append(shortcut)
            if done:
                self.session.save_analysis_cache(done)
            self.delta_applied.emit(done)
            self._finish(self._cancel.is_set(), plan_stale=bool(done))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The update", exc)

    @Slot(object)
    @_user_task
    def _run_verify(self, bookmarks: list[str] | None) -> None:
        try:
            self._reset_activity()
            self._emit_progress(0, 0, PHASE_VERIFY, force=True)
            self._batch_count = 0
            result = self.session.verify(
                bookmarks, cancel=self._cancel, on_path=self._on_verify_path, on_item=self._on_item,
                progress=self._analyze_progress, on_partial=self._stream_partial_or_batch,
                on_stage=self._emit_stage, preview_progress=self._preview_progress)
            self._flush_activity(force=True)
            self._emit_stage(PHASE_UPDATING)  # the rows are built next
            self.verify_finished.emit(result)
            self._finish(self._cancel.is_set(), plan_stale=True)  # checked later, in the background
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The refresh", exc)

    @Slot(object, object, object)
    @_user_task
    def _run_apply(self, history: HistoryStore, item_filter: object, cleanup_roots: object) -> None:
        try:
            if self.session.settings.cleanup.mode == "auto":  # automatic cleanup first, own batch
                self._emit_progress(0, 0, PHASE_CLEANUP, force=True)
                auto = self.session.auto_cleanup(
                    history, cancel=self._cancel,
                    progress=lambda d, t, _op: self._emit_progress(d, t, PHASE_CLEANUP),
                    roots=cleanup_roots if isinstance(cleanup_roots, list) else None)
                if auto is not None:
                    self.auto_cleanup_finished.emit(auto)
                    if self._cancel.is_set():
                        self.session.refresh_plan()
                        self.finished.emit(True)
                        return
            self._emit_progress(0, 0, PHASE_APPLY, force=True)
            report = self.session.apply(
                history, cancel=self._cancel, item_filter=item_filter if callable(item_filter) else None,
                progress=lambda d, t, _op: self._emit_progress(d, t, PHASE_APPLY), defer_cache=True)
            self.apply_finished.emit(report)
            self._finish(report.cancelled)  # rows prebuilt here, swapped in place by the window
            origins = self.session.take_cache_origins()
            if origins:  # saved by the interruptible background job, not inside the "Renaming…" task
                self._request_save_cache.emit(origins)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Apply", exc)

    @Slot(object)
    @_user_task
    def _run_undo(self, history: HistoryStore) -> None:
        try:
            self._emit_progress(0, 0, PHASE_UNDO, force=True)
            report = self.session.undo_last(history, cancel=self._cancel,
                progress=lambda d, t, _op: self._emit_progress(d, t, PHASE_UNDO))
            self.undo_finished.emit(report)
            self.finished.emit(False)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Undo", exc)

    @Slot(object, str)
    @_user_task
    def _run_undo_batch(self, history: HistoryStore, batch_id: str) -> None:
        try:
            self._emit_progress(0, 0, PHASE_UNDO, force=True)
            report = self.session.undo_batch(history, batch_id, cancel=self._cancel,
                progress=lambda d, t, _op: self._emit_progress(d, t, PHASE_UNDO))
            self.undo_finished.emit(report)
            self.finished.emit(False)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Undo", exc)


@dataclass(slots=True)
class CleanupActivity:
    """Batch of paths visited by the detection (sent to the UI thread)."""

    paths: list[str] = field(default_factory=list)
    count: int = 0
    path: str = ""


class CleanupWorker(QObject):
    """Detection, cleanup, restore and quarantine tasks of the cleanup dialogs, off the UI thread.

    One instance per dialog, living in its own QThread. Every write goes through the session
    (``cleanup_execute`` / ``restore_cleanup_batch`` / ``empty_quarantine``): the executor.
    """

    activity = Signal(object)  # CleanupActivity
    progress = Signal(int, int, str)
    detected = Signal(object)  # CleanupReport (read-only detection)
    executed = Signal(object, object)  # CleanupReport (updated), ExecutionReport | None
    restored = Signal(object)  # ExecutionReport
    quarantine_listed = Signal(object)  # list[QuarantineListing]
    quarantine_emptied = Signal(object)  # list[tuple[QuarantineListing, ExecutionReport | None]]
    failed = Signal(str)

    _request_detect = Signal(object)
    _request_execute = Signal(object, object, str, object)
    _request_restore = Signal(object, str)
    _request_list = Signal()
    _request_empty = Signal(object, object)

    def __init__(self, session: Session, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._cancel = threading.Event()
        self._buffer = CleanupActivity()
        self._last_flush = 0.0
        self._last_emit = 0.0
        self._request_detect.connect(self._run_detect)
        self._request_execute.connect(self._run_execute)
        self._request_restore.connect(self._run_restore)
        self._request_list.connect(self._run_list)
        self._request_empty.connect(self._run_empty)

    # -- UI-thread API -----------------------------------------------------------------------
    def detect(self, roots: list[Path]) -> None:
        self._cancel.clear()
        self._request_detect.emit(list(roots))

    def execute(self, report: CleanupReport, selection: list, action: str, history: HistoryStore) -> None:
        self._cancel.clear()
        self._request_execute.emit(report, list(selection), action, history)

    def restore(self, history: HistoryStore, batch_id: str) -> None:
        self._cancel.clear()
        self._request_restore.emit(history, batch_id)

    def list_quarantine(self) -> None:
        self._cancel.clear()
        self._request_list.emit()

    def empty_quarantine(self, roots: list[Path], history: HistoryStore) -> None:
        self._cancel.clear()
        self._request_empty.emit(list(roots), history)

    def cancel(self) -> None:
        self._cancel.set()

    # -- helpers -----------------------------------------------------------------------------
    def _on_path(self, path: Path) -> None:
        buf = self._buffer
        buf.paths.append(str(path))
        buf.count += 1
        buf.path = str(path)
        now = time.monotonic()
        if now - self._last_flush >= _FLUSH_INTERVAL:
            self._flush()

    def _flush(self) -> None:
        buf = self._buffer
        self._last_flush = time.monotonic()
        self.activity.emit(CleanupActivity(buf.paths, buf.count, buf.path))
        buf.paths = []

    def _emit_progress(self, done: int, total: int, phase: str, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_emit >= _PROGRESS_INTERVAL:
            self._last_emit = now
            self.progress.emit(done, total, phase)

    def _fail(self, what: str, exc: Exception) -> None:
        log.exception("%s failed", what)
        self.failed.emit(f"{what} failed ({type(exc).__name__}): {exc}")

    # -- tasks (worker thread) ---------------------------------------------------------------
    @Slot(object)
    def _run_detect(self, roots: list[Path]) -> None:
        try:
            self._buffer = CleanupActivity()
            self._last_flush = time.monotonic()
            self._emit_progress(0, 0, "Scanning", force=True)
            report = self.session.cleanup_detect(roots, cancel=self._cancel, on_path=self._on_path,
                                                 allow_volume_root=True)  # confirmed by the dialog
            self._flush()
            self.detected.emit(report)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The detection", exc)

    @Slot(object, object, str, object)
    def _run_execute(self, report: CleanupReport, selection: list, action: str,
                     history: HistoryStore) -> None:
        try:
            self._emit_progress(0, 0, PHASE_CLEANUP, force=True)
            result = self.session.cleanup_execute(
                report, selection, action, history, cancel=self._cancel,
                progress=lambda d, t, _op: self._emit_progress(d, t, PHASE_CLEANUP))
            self.executed.emit(report, result)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The cleanup", exc)

    @Slot(object, str)
    def _run_restore(self, history: HistoryStore, batch_id: str) -> None:
        try:
            self._emit_progress(0, 0, "Restoring", force=True)
            self.restored.emit(self.session.restore_cleanup_batch(history, batch_id))
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The restoration", exc)

    @Slot()
    def _run_list(self) -> None:
        try:
            roots = quarantine_roots(self.session.cleanup_roots(), self.session.settings,
                                     allow_volume_root=True)
            self.quarantine_listed.emit([list_quarantine(r, self.session.settings) for r in roots])
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("The quarantine listing", exc)

    @Slot(object, object)
    def _run_empty(self, roots: list[Path], history: HistoryStore) -> None:
        try:
            self._emit_progress(0, 0, "Deleting", force=True)
            self.quarantine_emptied.emit([self.session.empty_quarantine(r, history) for r in roots])
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            self._fail("Emptying the quarantine", exc)


class IndexWorker(QObject):
    """Walks the shortcut folders into the library index, on its own thread.

    It never touches the ``Session`` or its items: it only reads the shortcut paths it is given and
    writes the (thread-safe) :class:`FolderIndex`. Call :meth:`index` and :meth:`cancel` from the UI thread.
    """

    progress = Signal(str, int, str)  # shortcut, entries so far, current path (at most every 0.1 s)
    shortcut_indexed = Signal(object)  # IndexResult
    cache_diff = Signal(str, object)  # shortcut, CacheDiff: what changed since its analysis was cached
    finished = Signal(bool)  # cancelled
    failed = Signal(str)

    _request_index = Signal(object)

    def __init__(self, index: FolderIndex, parent: QObject | None = None, *,
                 diff_of: Callable[[str, FolderIndex], object] | None = None) -> None:
        super().__init__(parent)
        self.index_store = index
        self._diff_of = diff_of  # compares the fresh index with the analysis cache (read-only)
        self._cancel = threading.Event()
        self._last_emit = 0.0
        self._request_index.connect(self._run_index)

    def index(self, shortcuts: list[str]) -> None:
        self._cancel.clear()
        self._request_index.emit([str(s) for s in shortcuts])

    def cancel(self) -> None:
        """Request cancellation of the running walk (thread-safe)."""
        self._cancel.set()

    @Slot(object)
    def _run_index(self, shortcuts: list[str]) -> None:
        cancelled = False
        try:
            for shortcut in shortcuts:
                if self._cancel.is_set():
                    cancelled = True
                    break
                self._last_emit = 0.0
                result: IndexResult = self.index_store.index_shortcut(
                    shortcut, cancel=self._cancel,
                    progress=lambda n, path, s=shortcut: self._emit_progress(s, n, path))
                if result.cancelled:
                    cancelled = True
                    break
                self.shortcut_indexed.emit(result)
                if result.complete and self._diff_of is not None:
                    diff = self._diff_of(shortcut, self.index_store)
                    if diff is not None and not diff.empty:
                        self.cache_diff.emit(shortcut, diff)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            log.exception("indexing failed")
            self.failed.emit(f"Indexing failed ({type(exc).__name__}): {exc}")
        self.finished.emit(cancelled)

    def _emit_progress(self, shortcut: str, count: int, path: str) -> None:
        now = time.monotonic()
        if now - self._last_emit >= _INDEX_PROGRESS_INTERVAL:
            self._last_emit = now
            self.progress.emit(shortcut, count, path)


class _VolumeChecker(QObject):
    """Runs the availability checks and the remounts in its own thread (see :class:`VolumeMonitor`)."""

    request = Signal(object)  # list of paths to test
    remount = Signal(object, bool)  # {path: url}, only the unreachable ones
    answered = Signal(object)

    def __init__(self, checker: Callable[[list[str]], dict[str, bool]],
                 remounter: Callable[[dict[str, str], bool], dict[str, bool]]) -> None:
        super().__init__()
        self.checker = checker
        self.remounter = remounter
        self.request.connect(self._run)
        self.remount.connect(self._run_remount)

    def cancel(self) -> None:
        """A stat cannot be interrupted; present for :class:`WorkerThread`."""

    @Slot(object)
    def _run(self, paths: list[str]) -> None:
        try:
            self.answered.emit(self.checker(paths))
        except Exception:  # noqa: BLE001 - a failed check changes nothing
            log.exception("availability check failed")

    @Slot(object, bool)
    def _run_remount(self, targets: dict[str, str], only_offline: bool) -> None:
        try:
            self.answered.emit(self.remounter(targets, only_offline))
        except Exception:  # noqa: BLE001
            log.exception("remount failed")


class VolumeMonitor(QObject):
    """Knows which shortcut folders are reachable, without touching the disk on the UI thread.

    The answers live in :attr:`state` (a :class:`~cleanname.core.volume_state.VolumeStateCache`: any
    thread reads it, no I/O). :meth:`check` / :meth:`refresh` ask a background thread to test the paths
    (one probe per volume, then the folders of a reachable one); ``availability_changed(path, ok)`` is
    emitted (UI thread) when the answer for a path differs from the last known one.
    :meth:`start_polling` retests the reachable ones every :attr:`POLL_MS` and the unreachable ones every
    :attr:`INTERVAL_MS`, and a watcher on ``/Volumes`` retests everything on a mount or an unmount.
    :meth:`remount` silently mounts network volumes again (Keychain credentials) in that thread.
    ``volume_info(path, url, dev)`` reports what a reachable shortcut is mounted from.
    With ``synchronous`` (tests) everything runs inline.
    """

    #: unreachable shortcuts are retested this often (a dead NAS is not hammered)
    INTERVAL_MS = 30_000
    #: reachable ones too, sooner: a mount that died silently (VPN drop) is noticed
    POLL_MS = 10_000
    #: a path asked for is not asked again for this many seconds (its answer is on the way)
    REQUEST_TTL = 20.0
    #: folder watched for mounts and unmounts (None: no watcher; tests disable it)
    WATCH_DIR: str | None = "/Volumes"
    #: tests set it to True: the checks run inline, in the calling thread
    synchronous = False

    availability_changed = Signal(str, bool)
    #: first answer for a path (available or not): the window starts what waited for it
    availability_known = Signal(str, bool)
    volume_info = Signal(str, object, object)  # path, mount URL or None, st_dev or None
    #: a remount attempt started / ended for a volume (display name, all its shortcuts reachable)
    remount_started = Signal(str)
    remount_finished = Signal(str, bool)
    _remount_answer = Signal(object)  # from a remount thread to the UI thread
    #: every answer of a check, as {path: reachable} (after the signals above): the window remounts on the first
    checked = Signal(object)
    _refresh_request = Signal(object)  # from any thread to the UI thread (see :meth:`refresh`)
    #: parallel remounts (one per volume, never more than this at once)
    REMOUNT_THREADS = 3

    def __init__(self, parent: QObject | None = None, *,
                 checker: Callable[[list[str]], dict[str, bool]] | None = None) -> None:
        super().__init__(parent)
        self.checker = checker or self._probe
        self.state = volume_state.VolumeStateCache()  # last answers: any thread reads them, no I/O
        volume_state.use(self.state)  # what the widgets without a reference to the monitor read
        self._requested: dict[str, float] = {}  # path -> when it was asked, until answered (UI thread only)
        self._poll: QTimer | None = None
        #: device each path was last seen on (recorded in the state file; read by the checking thread)
        self.hints: dict[str, int | None] = {}
        self._learned: dict[str, int | None] = {}
        self._found: dict[str, tuple[str | None, int | None]] = {}
        self._found_lock = threading.Lock()
        self._checker_obj: _VolumeChecker | None = None
        self._runner: WorkerThread | None = None
        self._pool: ThreadPoolExecutor | None = None  # remounts: they never queue behind a check
        self._watcher = None
        self._debounce: QTimer | None = None
        self._remount_answer.connect(self._apply_remount)
        self._refresh_request.connect(self._enqueue)

    # -- checks (the checking thread) --------------------------------------------------------
    @staticmethod
    def _volume_key(path: str) -> str:
        """Shortcuts on one network volume share one reachability answer (and one remount)."""
        root = volumes.volume_root(path)
        return str(root) if root is not None else str(path)

    def _probe(self, paths: list[str]) -> dict[str, bool]:
        """Reachability of ``paths``: each volume is tested once, the volumes in parallel (a hung
        mount costs one bounded timeout, not one per shortcut)."""
        groups: dict[str, list[str]] = {}
        for path in paths:
            groups.setdefault(self._volume_key(path), []).append(path)
        out: dict[str, bool] = {}
        if len(groups) <= 1:
            for members in groups.values():
                out.update(self._probe_volume(members))
            return out
        with ThreadPoolExecutor(max_workers=min(len(groups), 6), thread_name_prefix="cleanname-vol") as pool:
            for answer in pool.map(self._probe_volume, groups.values()):
                out.update(answer)
        return out

    def _probe_volume(self, paths: list[str]) -> dict[str, bool]:
        out: dict[str, bool] = {}
        key = self._volume_key(paths[0])
        if key != paths[0]:
            was = self.state.volume(key)
            up = volumes.is_available(key)
            self.state.set_volume(key, up)  # published at once: every folder of this volume reads it
            if was is not up:  # first answer or a change: the folders already known on it follow
                paths = [*paths, *(p for p in self.state.paths() if p not in paths and self._volume_key(p) == key)]
            if not up:  # the volume itself is gone: all of them are
                for path in paths:
                    out[path] = False
                    self._learned.pop(path, None)
                return out
        for path in paths:
            hint = self.hints.get(path)
            ok = volumes.is_available(path, hint)
            if not ok and hint is not None:  # remounted: the device number changes, the mount is what counts
                ok = volumes.is_available(path)
            out[path] = ok
            if not ok:
                self._learned.pop(path, None)
                continue
            dev = volumes.device_of(path)
            if self._learned.get(path, -1) != dev:
                self._learned[path] = dev
                self.hints[path] = dev
                url = volumes.mount_source(path) if volumes.volume_root(path) is not None else None
                with self._found_lock:
                    self._found[path] = (url, dev)
        return out

    def _remount_volume(self, paths: list[str], url: str, only_offline: bool) -> dict[str, bool]:
        """One volume: probe, mount it once if needed (always when not ``only_offline``), probe again."""
        first = self.checker(paths) if only_offline else {}
        todo = [p for p in paths if not first.get(p, False)]
        if todo:
            volumes.try_remount(url, volumes.REMOUNT_TIMEOUT)
            first.update(self.checker(todo))
        return first

    def _remount_groups(self, targets: dict[str, str]) -> dict[str, tuple[list[str], str]]:
        groups: dict[str, tuple[list[str], str]] = {}
        for path, url in targets.items():
            groups.setdefault(self._volume_key(path), ([], url))[0].append(path)
        return groups

    def _remount(self, targets: dict[str, str], only_offline: bool) -> dict[str, bool]:
        """All the volumes of ``targets`` one after the other (the synchronous path; threads use a pool)."""
        out: dict[str, bool] = {}
        for paths, url in self._remount_groups(targets).values():
            out.update(self._remount_volume(paths, url, only_offline))
        return out

    def _remount_job(self, name: str, paths: list[str], url: str, only_offline: bool) -> None:
        """Pool thread: remount one volume and hand the answer to the UI thread."""
        try:
            self.remount_started.emit(name)
            result = self._remount_volume(paths, url, only_offline)
        except RuntimeError:  # the window is gone (C++ object deleted)
            return
        except Exception:  # noqa: BLE001
            log.exception("remount failed")
            result = {}
        try:
            self._remount_answer.emit((name, result))
        except RuntimeError:
            pass

    @Slot(object)
    def _apply_remount(self, answer: tuple[str, dict[str, bool]]) -> None:  # UI thread
        name, result = answer
        self._apply(result)
        self.remount_finished.emit(name, bool(result) and all(result.values()))

    # -- UI-thread API -------------------------------------------------------------------------
    def _start(self) -> _VolumeChecker:
        if self._checker_obj is None:
            self._checker_obj = _VolumeChecker(self.checker, self._remount)
            self._checker_obj.answered.connect(self._apply)
            self._runner = WorkerThread(self._checker_obj, self, "cleanname-volumes")
        return self._checker_obj

    def stop(self, timeout_ms: int = 2000) -> bool:
        """Stop the checking thread (False if a blocked disk call keeps it alive; remounts end by themselves)."""
        if self._poll is not None:
            self._poll.stop()
        if self._pool is not None:
            pool, self._pool = self._pool, None
            pool.shutdown(wait=False, cancel_futures=True)
        if self._runner is not None:
            runner, self._runner = self._runner, None
            return runner.stop(timeout_ms)
        return True

    def watch(self, on_change: Callable[[], None]) -> None:
        """Retest when something is mounted or unmounted under :attr:`WATCH_DIR` (debounced)."""
        if self.WATCH_DIR is None or self.synchronous or self._watcher is not None:
            return
        self._watcher = QFileSystemWatcher([self.WATCH_DIR], self)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(1000)
        self._debounce.timeout.connect(on_change)
        self._watcher.directoryChanged.connect(lambda _p: self._debounce.start())

    def is_available(self, path: str) -> bool:
        """Last known answer, from the cache (no disk call, any thread). A path nobody has tested yet counts
        as available and is asked for in the background (not with inline checks: a read must not re-enter the UI)."""
        known = self.state.get(path)
        if known is None:
            if not self.synchronous:
                self.refresh([str(path)])
            return True
        return known

    def is_known(self, path: str) -> bool:
        """Has the path been tested at least once?"""
        return self.state.answered(path) is not None

    def check(self, paths: list[str]) -> None:
        paths = [str(p) for p in paths]
        if not paths:
            return
        self._requested.update(dict.fromkeys(paths, time.monotonic()))
        if self.synchronous:
            self._apply(self.checker(paths))
        elif self._runner is not None or self._checker_obj is None:
            self._start().request.emit(paths)

    def refresh(self, paths: list[str]) -> None:
        """Ask for fresh answers without blocking, from any thread: the check runs in the background and
        ``availability_changed`` reports a difference. A path already asked for lately is skipped."""
        paths = [str(p) for p in paths]
        if paths:
            self._refresh_request.emit(paths)

    @Slot(object)
    def _enqueue(self, paths: list[str]) -> None:  # UI thread
        now = time.monotonic()
        todo = [p for p in paths if p not in self._requested or now - self._requested[p] >= self.REQUEST_TTL]
        if todo:
            self.check(todo)

    def forget(self, paths: list[str]) -> None:
        """Drop paths nobody watches any more (dropped files): they are no longer retested."""
        self.state.forget(paths)
        for path in paths:
            self._requested.pop(str(path), None)

    def start_polling(self) -> None:
        """Retest in the background: reachable folders every :attr:`POLL_MS`, unreachable ones every
        :attr:`INTERVAL_MS` (not with inline checks, which the tests drive by hand)."""
        if self.synchronous or self._poll is not None:
            return
        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._poll_due)
        self._poll.start()

    def _poll_due(self) -> None:
        slack = 0.9  # a tick a little early still finds the answer due
        self.refresh(self.state.due(self.POLL_MS / 1000 * slack, self.INTERVAL_MS / 1000 * slack))

    def recheck_unavailable(self) -> None:
        self.check(self.state.paths(ok=False))

    def recheck_all(self) -> None:
        self.check(self.state.paths())

    def remount(self, targets: dict[str, str], *, only_offline: bool = True) -> None:
        """Mount the network volumes of ``targets`` ({shortcut: URL}) again, then retest them.

        With ``only_offline`` (launch) the reachable ones are left alone; a manual Reconnect forces it.
        """
        targets = {str(p): u for p, u in targets.items() if u}
        if not targets:
            return
        if self.synchronous:
            self._apply(self._remount(targets, only_offline))
        elif self._runner is not None or self._checker_obj is None:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=self.REMOUNT_THREADS,
                                                thread_name_prefix="cleanname-remount")
            for key, (paths, url) in self._remount_groups(targets).items():
                name = Path(key).name or key
                self._pool.submit(self._remount_job, name, paths, url, only_offline)

    @Slot(object)
    def _apply(self, result: dict[str, bool]) -> None:  # UI thread
        with self._found_lock:
            found, self._found = self._found, {}
        for path, (url, dev) in found.items():
            self.volume_info.emit(path, url, dev)
        for path, ok in result.items():
            self._requested.pop(path, None)
            previous = self.state.set_path(path, ok)
            if previous != ok:
                if previous is None:
                    self.availability_known.emit(path, ok)
                if previous is not None or not ok:  # a first "available" answer is the default
                    self.availability_changed.emit(path, ok)
        self.checked.emit(result)


class WorkerThread:
    """A worker moved to its own QThread; ``stop()`` cancels, quits and waits (idempotent)."""

    #: threads that did not stop in time: kept alive (and unparented) so Qt never destroys a running one
    leaked: list[QThread] = []

    def __init__(self, worker: QObject, parent: QObject, name: str) -> None:
        self.worker = worker
        self.thread = QThread(parent)
        self.thread.setObjectName(name)
        worker.moveToThread(self.thread)
        self.thread.start()

    def request_stop(self) -> None:
        """Ask the worker to stop and its event loop to quit, without waiting."""
        self.worker.cancel()
        self.thread.quit()

    def stop(self, timeout_ms: int = 2000) -> bool:
        """Cancel, quit and wait at most ``timeout_ms``; False when the thread is still running."""
        self.request_stop()
        return abandon_if_running(self.thread, timeout_ms)

    def run_when_finished(self, callback: Callable[[], None]) -> bool:
        """Let the thread end after its current task (never cut short) and call ``callback`` (a slot of a QObject,
        queued to its thread) once it has. False when the thread has already ended: the caller acts now."""
        if not self.thread.isRunning():
            return False
        self.thread.quit()
        self.thread.finished.connect(callback)
        return self.thread.isRunning()  # ended in between: ``callback`` may also run, it must be idempotent


def abandon_if_running(thread: QThread, timeout_ms: int) -> bool:
    """Wait for ``thread``; if it is stuck (a blocked disk call), keep it alive instead of destroying it."""
    if thread.wait(max(0, int(timeout_ms))):
        return True
    log.warning("%s thread did not stop in time", thread.objectName())
    thread.setParent(None)
    WorkerThread.leaked.append(thread)
    return False
