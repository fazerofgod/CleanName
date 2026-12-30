"""Pure working state of a CleanName session (no Qt): items, mode, overrides, plan."""

from __future__ import annotations

import copy
import logging
import os
import dataclasses
import re
import sqlite3
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core.analysis import AnalysisContext, is_generic_folder, analyze_items, make_context, refresh_item_proposal
from cleanname.core import volume_state, volumes
from cleanname.core.config import NamingSettings, Settings, save_settings
from cleanname.core.executor import ExecutionReport, execute
from cleanname.core.ondisk import on_disk_path
from cleanname.core.cleanup import (
    CleanupCandidate,
    CleanupReport,
    empty_quarantine,
    execute_cleanup,
    run_auto_cleanup,
)
from cleanname.core.cleanup import detect as cleanup_detect
from cleanname.core.history import KIND_APPLY, KIND_CLEANUP, KIND_UNDO, BatchSummary, HistoryStore
from cleanname.core.inplace import IGNORE, NeighboursNeeded, analyze_plex, is_valid_override, split_override
from cleanname.core.analysis_cache import (
    ROOT_REL, AnalysisCache, CacheDiff, CacheRow, compute_diff, config_fingerprint, item_from_data, item_to_data)
from cleanname.core.library_index import FolderIndex
from cleanname.core.user_edits import SavedEdit, UserEditsStore
from cleanname.core.models import (
    Conflict,
    ConflictKind,
    ExtraCategory,
    ItemStatus,
    MediaItem,
    MediaType,
    Mode,
    Operation,
    OperationPlan,
    OpState,
    OpType,
    valid_added,
)
from cleanname.core.normalize import sanitize_component
from cleanname.core.plex import build_sidecar_target
from cleanname.core.planner import (
    free_target,
    _SIDECAR_ROLES,
    _Probe,
    build_group_plans,
    build_plan,
    protected_dirs_for,
    recheck_collisions,
)
from cleanname.core.problems import REFRESH, RENAME, repair_of
from cleanname.core.structural import (
    StructuralAction,
    StructuralChange,
    actions_by_origin,
    structural_by_origin,
)
from cleanname.core.rename_rules import Rule
from cleanname.core.shortcut_state import ShortcutRecord, now_iso
from cleanname.core.progressive import PROGRESSIVE_MIN_ITEMS, pending_items, plan_chunks
from cleanname.core.scanner import ScanResult, added_time_ns, is_filtered_name, scan

log = logging.getLogger(__name__)

MSG_CHANGED = "Changed on disk since last scan — refresh this shortcut"
MSG_MISSING = "Missing on disk — refresh this shortcut"
MSG_OFFLINE = "Volume offline"
#: stages reported by :meth:`Session.verify` through ``on_stage`` (the UI shows them in its footer)
STAGE_UPDATING = "Updating list"
STAGE_SAVING = "Saving cache"

_TOGGLEABLE = (ItemStatus.READY, ItemStatus.REVIEW)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


@dataclass(slots=True)
class VerifyResult:
    """Outcome of :meth:`Session.verify`."""

    added: list[MediaItem] = field(default_factory=list)
    compliant: int = 0  # groups already in Plex form
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    folders: int = 0  # bookmarks actually scanned
    to_rename: dict[str, int] = field(default_factory=dict)  # bookmark -> groups newly listed
    missing: list[str] = field(default_factory=list)  # bookmarks whose folder no longer exists
    files_scanned: int = 0
    folders_scanned: int = 0
    records: dict[str, ShortcutRecord] = field(default_factory=dict)  # bookmark -> its own outcome
    truncated: bool = False  # a scan stopped at the item limit (never for shortcuts: no limit)



@dataclass(slots=True)
class UserEdits:
    """What the user chose in the interface, kept in memory until Apply (one place, easy to save).

    The content types and the manual names live on the items (``content_override``, ``user_name``,
    ``Session.inclusion_overrides`` for exclusions); the selection lives here. Everything is keyed
    by item id; :meth:`Session.user_edits_snapshot` turns it into a source-path keyed dict for a
    future persistence between two launches.
    """

    #: items the user checked: only these are applied (nothing is checked by default)
    checked: set[str] = field(default_factory=set)
    #: folders the user explicitly unchecked (a folder otherwise follows the files it contains)
    unchecked_dirs: set[str] = field(default_factory=set)
    #: bumped on every change of the selection (cache key of the Apply counter)
    version: int = 0

    def clear(self) -> None:
        self.checked.clear()
        self.unchecked_dirs.clear()
        self.version += 1


GROUP_PREFIX = "group:"


def is_group_item(item: MediaItem) -> bool:
    """Is ``item`` the stand-in of a virtual group row (never part of ``Session.items``)?"""
    return item.id.startswith(GROUP_PREFIX)


@dataclass(slots=True)
class GroupInfo:
    """What a folder row of the Files list shows: a real folder of the disk (its current path)."""

    kind: str = "folder"
    files: int = 0  # file rows in the folder and its sub-folders (linked files included)
    added: int | None = None  # most recent creation date (ns) of the files below; None: unknown


@dataclass(slots=True)
class RowNode:
    """A row of the list: a main video (or orphan file) with its extras and sidecars.

    A folder row (``group`` set) stands for a real folder of the list: it holds the rows of the
    files (and sub-folders) that really are in it. Its ``item`` is a stand-in, not a member of the
    session. Linked files only nest under a main video of the SAME folder.
    """

    item: MediaItem
    children: list[RowNode] = field(default_factory=list)
    group: GroupInfo | None = None


def walk_rows(rows: Iterable[RowNode]) -> Iterator[RowNode]:
    """Every row of ``rows`` and below, depth first (folder rows included)."""
    for row in rows:
        yield row
        yield from walk_rows(row.children)


def file_rows(rows: Iterable[RowNode]) -> list[RowNode]:
    """The rows of ``rows`` (and below) that are files of the session, not folder rows."""
    return [r for r in walk_rows(rows) if r.group is None]


def is_pending_batch(rows: list[RowNode]) -> bool:
    """Are ``rows`` "Analyzing…" rows (streamed before their analysis)?"""
    files = file_rows(rows)
    return bool(files) and files[0].item.status is ItemStatus.ANALYZING


def count_files(rows: list[RowNode]) -> int:
    """File rows of ``rows`` (folder rows are not counted)."""
    return len(file_rows(rows))


@dataclass(slots=True)
class FolderRow:
    """A folder with a target, or a virtual row for a folder that will be created."""

    path: Path
    target: Path | None = None
    item: MediaItem | None = None
    virtual: bool = False
    origin: str | None = None  # source of the folder (None: dropped or added)


def current_paths(paths: Iterable[Path], moves: list[tuple[Path, Path]]) -> set[Path]:
    """Where ``paths`` are once ``moves`` ran (a renamed folder carries what did not move itself)."""
    by_source = _index_moves(moves)
    return {_follow_moves(p, by_source) for p in paths}


def _index_moves(moves: Iterable[tuple[Path, Path]]) -> dict[Path, list[tuple[int, Path]]]:
    by_source: dict[Path, list[tuple[int, Path]]] = {}
    for order, (source, target) in enumerate(moves):
        by_source.setdefault(source, []).append((order, target))
    return by_source


def _follow_moves(path: Path, by_source: dict[Path, list[tuple[int, Path]]]) -> Path:
    """``path`` after the indexed moves applied in order: each takes the path or one of its ancestors.

    Linear in the depth of the path: the earliest move (after the last one taken) that applies is
    found by looking the path and its ancestors up.
    """
    last = -1
    while True:
        best: tuple[int, Path, Path] | None = None
        for probe in (path, *path.parents):
            for order, target in by_source.get(probe, ()):
                if order > last and (best is None or order < best[0]):
                    best = (order, probe, target)
        if best is None:
            return path
        last, probe, target = best
        path = target if probe == path else target / path.relative_to(probe)


def _relative(path: Path, base: Path) -> str:
    """``path`` relative to ``base`` ("." for the folder itself); the absolute path if outside."""
    try:
        return str(path.relative_to(base))
    except ValueError:
        return str(path)


def _real_of(path: Path, memo: dict[Path, str]) -> str:
    """``os.path.realpath`` with every folder resolved once (``memo``) instead of once per file."""
    hit = memo.get(path)
    if hit is None:
        parent = path.parent
        if parent == path or path.name in ("", ".", ".."):
            hit = os.path.realpath(path)
        else:
            candidate = os.path.join(_real_of(parent, memo), path.name)
            hit = os.path.realpath(candidate) if os.path.islink(candidate) else candidate
        memo[path] = hit
    return hit


def _changes(item: MediaItem) -> bool:
    return item.target_path is not None and _nfc(str(item.target_path)) != _nfc(str(item.source))


@dataclasses.dataclass(slots=True)
class _OriginPlan:
    """The plan of one origin, kept for the incremental refresh."""

    prints: tuple
    ops: list[Operation]
    cleanup_dirs: list[Path]


class Session:
    """Items being worked on, with manual overrides that survive re-analysis."""

    def __init__(self, settings: Settings, mode: Mode = Mode.PLEX,
                 rename_rules: list[Rule] | None = None, *, settings_file: Path | None = None,
                 library_index: FolderIndex | None = None) -> None:
        self.settings = settings
        self._library_index = library_index  # injected, or created on first use
        self._cache: AnalysisCache | None = None  # analysed content of the shortcuts (created on first use)
        self._cache_blanks: dict[str, dict[str, CacheRow]] = {}  # scanned entries that gave no item
        self._edits_store: UserEditsStore | None = None  # persisted user edits, created on first use
        self.settings_file = settings_file  # None: default settings path
        self.plan: OperationPlan | None = None
        #: structural changes per source (see core.structural), computed with the plan (off the UI
        #: thread); None until a plan is built and whenever the items change
        self.structural_by_origin: dict[str | None, list[StructuralChange]] | None = None
        self.actions_by_origin: dict[str | None, list[StructuralAction]] | None = None  # + alerts
        self.pending_count = 0
        self._conflicts: dict[str, tuple[ItemStatus, str]] = {}
        self._reported: set[str] = set()
        self._cache_origins_after: set[str] = set()  # shortcuts whose cache an Apply left to be saved
        self.mode = mode
        self.rename_rules: list[Rule] = list(rename_rules or [])
        self.items: list[MediaItem] = []
        self.input_paths: list[Path] = []
        #: ids of shortcut items a drop re-listed: they stay in their shortcut and Drops shows them too
        self.drop_pins: set[str] = set()
        self.inclusion_overrides: dict[str, bool] = {}
        self._previous_status: dict[str, ItemStatus] = {}
        self._ctx: AnalysisContext | None = None
        #: folder listings used by the in-place analysis, per (folder, excluded folder); dropped
        #: whenever the disk or the item list may have changed
        self._siblings: dict[tuple[Path, Path | None], list[str]] = {}
        self._real_sources: dict[Path, str] = {}  # source -> realpath, memoized when scanned (drop dedup)
        self.bookmark_moves: list[tuple[str, str]] = []  # (old, new) of renamed/moved bookmarks, until taken
        #: shortcuts whose full content was loaded by a verification
        self.loaded_origins: set[str] = set()
        #: loaded shortcuts whose content comes from a cache written under another configuration
        #: (shown as is until a verify analyses them again; never saved before that)
        self.stale_origins: set[str] = set()
        #: shortcuts loaded from a cache written before the creation date ("added") existed: some of their
        #: files lack it until :meth:`backfill_added` has run
        self.added_missing: set[str] = set()
        #: operations ready to run per origin (None: dropped items), refreshed with the plan
        self.pending_by_origin: dict[str | None, int] = {}
        #: what the user chose (selection), kept in memory until Apply
        self.user_edits = UserEdits()
        #: items whose disk conflicts are not known yet (their group changed after the last plan)
        self.pending_check: set[str] = set()
        #: serialises plan rebuilds: the worker and a stray caller never interleave
        self._plan_lock = threading.RLock()
        #: folders listed by the last verify (kept for the one plan check that follows it, then dropped)
        self._scan_listing: dict[Path, dict[str, str]] | None = None
        #: plan kept per origin (None: drops) for the incremental refresh: what the items looked like
        #: (fingerprint), their validated operations and the folders their plan would clean up
        self._origin_plans: dict[str | None, _OriginPlan] = {}
        #: is a shortcut folder reachable? The window plugs the volume monitor's cached answer in; the
        #: default asks the disk (a stale empty mountpoint of an unmounted NAS counts as unreachable)
        self.is_origin_available: Callable[[str], bool] = lambda origin: volumes.is_available(origin)
        #: markers written on rows by an Apply (changed on disk, offline, failed), by source path;
        #: re-applied after every analysis, dropped when the shortcut is verified again
        self.apply_alerts: dict[str, tuple[ItemStatus, str]] = {}

    def rename_estimate(self) -> int:
        """Items that would be renamed, from the analysis alone (no plan, no disk): what a summary can
        say before the background plan check has produced the exact :attr:`pending_count`."""
        return sum(1 for i in self.items if i.included and _changes(i))

    def offline_origins(self, origins: Iterable[str | None]) -> set[str]:
        """The shortcuts among ``origins`` that are not reachable (one availability call each)."""
        return {o for o in {o for o in origins if o} if not self.is_origin_available(o)}

    @property
    def library_index(self) -> FolderIndex:
        """Index of the shortcut trees (default location, created lazily; no I/O until used)."""
        if self._library_index is None:
            self._library_index = FolderIndex()
        return self._library_index

    @property
    def analysis_cache(self) -> AnalysisCache:
        if self._cache is None:
            self._cache = AnalysisCache()
        return self._cache

    def cache_fingerprint(self) -> str:
        return config_fingerprint(self.settings)

    def has_cache(self, origin: str, *, allow_stale: bool = False) -> bool:
        """Is the shortcut cached? ``allow_stale``: also when written under another configuration."""
        try:
            return self.analysis_cache.has(origin, self.cache_fingerprint(), allow_stale=allow_stale)
        except (sqlite3.Error, OSError):
            return False

    def save_analysis_cache(self, origins: Iterable[str]) -> None:
        """Write the items of the shortcuts to the cache (a failure never breaks the session)."""
        fingerprint = self.cache_fingerprint()
        origins = list(origins)
        offline = self.offline_origins(origins)
        for origin in origins:
            if origin in offline:  # never overwrite the cache with what an unreachable volume shows
                continue
            if origin in self.stale_origins:  # only a verify (which clears the mark) may write it again
                continue
            base = Path(origin)
            rows: dict[str, CacheRow] = dict(self._cache_blanks.get(origin, {}))
            for item in self.items:
                if item.origin != origin or (item.source != base and base not in item.source.parents):
                    continue
                if item.is_dir:
                    size, mtime = 0, 0
                elif item.size is not None and item.mtime is not None:  # recorded by the scan: no stat per item
                    size, mtime = item.size, item.mtime
                else:
                    try:
                        st = os.lstat(item.source)
                    except OSError:
                        continue
                    size, mtime = st.st_size, st.st_mtime_ns
                rel = ROOT_REL if item.source == base else str(item.source.relative_to(base))
                rows[rel] = CacheRow(rel, item.is_dir, size, mtime, item_to_data(item, base))
            try:
                self.analysis_cache.save(origin, fingerprint, rows.values())
            except (sqlite3.Error, OSError) as exc:
                log.warning("Analysis cache: could not save %s: %s", origin, exc)

    def loaded_fresh_origins(self) -> list[str]:
        """Loaded shortcuts whose cache may be written (not shown from a stale cache), sorted."""
        return sorted(self.loaded_origins - self.stale_origins)

    def load_cached(self, origins: Iterable[str], *, allow_stale: bool = False) -> list[str]:
        """List the cached content of shortcuts without parsing anything; returns those loaded.

        ``allow_stale``: a cache written under another configuration is listed too (its origin is
        then in :attr:`stale_origins`); otherwise it is ignored."""
        loaded: list[str] = []
        fingerprint = self.cache_fingerprint()
        for origin in origins:
            base = Path(origin)
            if origin in self.loaded_origins:
                continue
            try:
                state = self.analysis_cache.load_state(origin, fingerprint, allow_stale=allow_stale)
            except (sqlite3.Error, OSError, ValueError) as exc:
                log.warning("Analysis cache: could not read %s: %s", origin, exc)
                continue
            if state is None:
                continue
            rows, stale = state
            try:
                items = [item_from_data(r.data, base) for r in rows if r.data]
            except (ValueError, KeyError, TypeError) as exc:
                log.warning("Analysis cache: unusable for %s: %s", origin, exc)
                continue
            known = {i.source for i in self.items}  # stored paths as they are: no disk call per item
            items = [i for i in items if i.source not in known]
            for item in items:
                item.origin = origin
            self._cache_blanks[origin] = {r.relpath: r for r in rows if r.data is None}
            self.add_items(items, [], apply_edits=False)
            self._restore_edits(items)
            self.loaded_origins.add(origin)
            if stale:
                self.stale_origins.add(origin)
            if any(i.added is None and not i.is_dir for i in items):
                self.added_missing.add(origin)
            loaded.append(origin)
        return loaded

    def origin_known_reachable(self, origin: str) -> bool:
        """Is the shortcut known to be reachable without touching the disk? A folder on a volume needs
        the monitor's positive answer; a local one is simply asked."""
        if volume_state.on_volume(origin):
            return volume_state.active().get(origin) is True
        return self.is_origin_available(origin)

    def backfill_added(self, origins: Iterable[str], *, cancel: threading.Event | None = None,
                       threads: int = 8) -> list[str]:
        """Fill the creation date of the cached items that lack it (one lstat each, ``threads`` at a
        time), for the loaded shortcuts of ``origins`` known to be reachable; then re-save their cache.
        Never call it from the UI thread. Returns the shortcuts completed."""
        ready, targets = self.backfill_plan(origins)
        if not ready:
            return []
        self.backfill_probe(targets, cancel, threads)
        if cancel is not None and cancel.is_set():
            return []
        return self.backfill_complete(ready)

    def backfill_plan(self, origins: Iterable[str]) -> tuple[list[str], list[MediaItem]]:
        """(shortcuts to backfill, their files without creation date); empty when none is reachable."""
        ready = sorted(o for o in origins if o in self.added_missing and o in self.loaded_origins
                       and self.origin_known_reachable(o))
        if not ready:
            return [], []
        wanted = set(ready)
        return ready, [i for i in list(self.items)
                       if i.origin in wanted and not i.is_dir and i.added is None]

    @staticmethod
    def backfill_probe(targets: list[MediaItem], cancel: threading.Event | None = None,
                       threads: int = 8) -> None:
        """One lstat per file (``threads`` at a time): sets ``added`` on the ones that answer."""
        def probe(item: MediaItem) -> int | None:
            if cancel is not None and cancel.is_set():
                return None
            try:
                return added_time_ns(item.source, os.lstat(item.source))
            except OSError:
                return None

        with ThreadPoolExecutor(threads) as pool:
            for item, ns in zip(targets, pool.map(probe, targets)):
                if ns is not None:
                    item.added = ns

    def backfill_complete(self, ready: list[str]) -> list[str]:
        """End of a backfill: re-save the cache of the shortcuts still loaded; returns them."""
        done = [o for o in ready if o in self.loaded_origins]
        self.added_missing.difference_update(done)  # a file that gave nothing stays unknown: not retried
        self.save_analysis_cache(done)
        return done

    def _restore_edits(self, items: list[MediaItem]) -> None:
        """Re-apply the saved user edits to cached items; groups whose edits differ are re-analysed."""
        edits = self.user_edits
        dirty: list[MediaItem] = []
        for item in items:
            saved = self.edits_store.get(item.source)
            want = (saved.content, saved.name) if saved else (None, None)
            if (item.content_override, item.user_name) != want:
                item.content_override, item.user_name = want
                dirty.append(item)
            if saved and saved.checked:
                edits.checked.add(item.id)
            if saved and saved.unchecked_dir:
                edits.unchecked_dirs.add(item.id)
        edits.version += 1
        done: set[str] = set()
        for item in dirty:
            key = item.group_id or item.id
            if key not in done:
                done.add(key)
                self._reanalyze_group(item)
        if dirty:
            self._apply_ignores(self.items)

    def cache_diff(self, origin: str, index: FolderIndex) -> CacheDiff | None:
        """Changes of a shortcut since its cache was written (read-only; None: no valid cache)."""
        try:
            keys = self.analysis_cache.keys(origin, self.cache_fingerprint())
            if keys is None:
                return None
            return compute_diff(keys, index.entries(origin), self.scan_accepts)
        except (sqlite3.Error, OSError):
            return None

    def scan_accepts(self, rel: str) -> bool:
        """Would a scan of the shortcut list this relative path (depth, hidden, excluded names)?"""
        parts = Path(rel).parts
        return len(parts) <= self.settings.scan.max_depth and not any(
            is_filtered_name(part, self.settings) for part in parts)

    def _scope_root_for(self, folder: Path) -> Path:
        container = folder in self._container_dirs() or is_generic_folder(folder.name)
        return folder if container else folder.parent

    def apply_cache_diff(self, origin: str, diff: CacheDiff, *,
                         cancel: threading.Event | None = None) -> bool:
        """Update a loaded shortcut from a diff: additions and modified files are analysed, removals
        leave the list, the touched groups are re-analysed. False when nothing was done."""
        if origin not in self.loaded_origins or diff.empty or not self.is_origin_available(origin):
            return False
        base = Path(origin)
        self._drop_alerts(base / r for r in (*diff.removed, *diff.changed, *diff.added))
        self.invalidate_caches()
        blanks = self._cache_blanks.setdefault(origin, {})
        for rel in (*diff.removed, *diff.changed):
            blanks.pop(rel, None)
        by_rel = {str(i.source.relative_to(base)): i for i in self.items
                  if i.origin == origin and base in i.source.parents}
        gone = [by_rel[r].id for r in (*diff.removed, *diff.changed) if r in by_rel]
        self.remove(gone, with_linked=False)
        wanted = [r for r in (*diff.added, *diff.changed) if self.scan_accepts(r)]
        new: list[MediaItem] = []
        if wanted:
            result = scan([base / r for r in wanted], self.settings, Mode.PLEX, cancel=cancel,
                          allow_exceed_limit=True, folder_behavior="itself",
                          existing_real=self._known_reals())
            self._real_sources.update(result.reals)
            new = result.items
        if cancel is not None and cancel.is_set():
            return False
        have = {str(i.source.relative_to(base)) for i in new}
        for rel in (*diff.added, *diff.changed):  # entries that gave no item are not scanned again
            if rel not in have:
                try:
                    st = os.lstat(base / rel)
                except OSError:
                    continue
                is_dir = (base / rel).is_dir()
                blanks[rel] = CacheRow(rel, is_dir, 0 if is_dir else st.st_size, 0 if is_dir else st.st_mtime_ns)
        scope = self._scope_root_for(base)
        for item in new:
            item.scope_root = scope
            item.origin = origin
        self.add_items(new, [])
        touched: set[Path] = set()
        for rel in (*diff.added, *diff.changed, *diff.removed):
            parent = (base / rel).parent
            touched.add(parent)
            while parent != base and base in parent.parents:
                parent = parent.parent
                if parent != base:
                    touched.add(parent)
        fresh = {i.id for i in new}
        near = [i for i in self.items if i.origin == origin and i.id not in fresh and i.source.parent in touched]
        groups = {i.group_id for i in near if i.group_id}
        batch = list({i.id: i for i in (*near, *(i for i in self.items if i.id not in fresh
                                                  and i.group_id in groups), *new)}.values())
        batch = self._with_collections(batch)
        if batch and not analyze_plex(batch, self.settings, self._context().parser, reuse_release=True,
                                      siblings_cache=self._siblings, cancel=cancel):
            return False
        self._apply_manual_names(batch)
        self._apply_ignores(batch)
        return True

    @property
    def edits_store(self) -> UserEditsStore:
        """Persistent user edits (names, content types, Ignore), saved automatically."""
        if self._edits_store is None:
            self._edits_store = UserEditsStore()
        return self._edits_store

    def _remember(self, items: Iterable[MediaItem]) -> None:
        """Save the user's choices on ``items`` (autosave, debounced; nothing is applied)."""
        edits = self.user_edits
        for item in items:
            self.edits_store.update(item.source, SavedEdit(
                name=item.user_name, content=item.content_override,
                checked=item.id in edits.checked, unchecked_dir=item.id in edits.unchecked_dirs))

    def _load_edits(self, items: Iterable[MediaItem]) -> None:
        """Give new items the choices saved for their path."""
        edits = self.user_edits
        for item in items:
            saved = self.edits_store.get(item.source)
            if saved is None:
                continue
            item.user_name = saved.name
            item.content_override = saved.content
            if saved.checked:
                edits.checked.add(item.id)
            if saved.unchecked_dir:
                edits.unchecked_dirs.add(item.id)
        edits.version += 1

    def _apply_ignores(self, items: Iterable[MediaItem]) -> None:
        """Ignore = content type "ignore": the item, its sidecars and everything below a folder
        ignored are left out of the plan (target dropped, status Excluded)."""
        items = list(items)
        ignored_dirs = {i.source for i in (*self.items, *items) if i.is_dir and i.content_override == IGNORE}
        by_id = None
        for item in items:
            hit = item.content_override == IGNORE or any(p in ignored_dirs for p in item.source.parents)
            if not hit and item.parent_id is not None:
                by_id = by_id or self.item_map()
                owner = by_id.get(item.parent_id)
                hit = owner is not None and owner.content_override == IGNORE
            item.ignored = hit
            if hit:
                item.target_path = None
                item.proposed_name = None
                item.included = False
                item.status = ItemStatus.EXCLUDED

    def set_ignored(self, item_ids: Iterable[str], value: bool) -> list[MediaItem]:
        """Ignore (or stop ignoring) items; remembered. Returns the items whose proposal changed."""
        wanted = set(item_ids)
        chosen = [i for i in self.items if i.id in wanted]
        if not chosen:
            return []
        groups: dict[str, list[MediaItem]] = {}
        for item in chosen:
            for member in self._group_of(item):
                groups.setdefault(member.id, member)  # type: ignore[arg-type]
        scope = self._with_collections(list(groups.values()))
        before = {i.id: self._fingerprint(i) for i in scope}
        for item in chosen:
            item.content_override = IGNORE if value else None
            item.user_name = None
            self._conflicts.pop(item.id, None)
        if self.mode is Mode.PLEX:
            done: set[str] = set()
            for item in chosen:
                key = item.group_id or item.id
                if key in done:
                    continue
                done.add(key)
                self._reanalyze_group(item)
            self._apply_ignores(self.items if value else scope)
        self._remember(chosen)
        return [i for i in scope if self._fingerprint(i) != before[i.id]]

    def _index_call(self, what: str, call: Callable[[FolderIndex], None]) -> None:
        """Run an index update; the index is only a cache, so a failure never breaks a rename."""
        try:
            call(self.library_index)
        except (sqlite3.Error, OSError) as exc:
            log.warning("Library index: %s failed: %s", what, exc)

    # -- configuration -----------------------------------------------------------------------
    def set_mode(self, mode: Mode) -> None:
        """Change the mode; the caller re-runs :meth:`analyze`."""
        self.mode = mode
        self._ctx = None

    def set_rules(self, rules: list[Rule]) -> None:
        """Replace the rename rules; the caller re-runs :meth:`analyze`."""
        self.rename_rules = list(rules)
        self._ctx = None

    def _context(self) -> AnalysisContext:
        if self._ctx is None:
            self._ctx = make_context(self.settings, self.mode, self.rename_rules)
        return self._ctx

    # -- content -----------------------------------------------------------------------------
    def scan_paths(
        self, paths: list[Path], *, allow_exceed_limit: bool = False,
        cancel: threading.Event | None = None,
        progress: Callable[[int], None] | None = None,
    ) -> ScanResult:
        """Scan ``paths`` into new items (not yet added to the session)."""
        return scan(list(paths), self.settings, self.mode,
                    existing_real=self._known_reals(), cancel=cancel, progress=progress,
                    allow_exceed_limit=allow_exceed_limit)

    def invalidate_caches(self, folders: Iterable[Path] | None = None) -> None:
        """Forget the cached folder listings (the disk or the item list changed).

        ``folders``: only the listings of these folders (what a drop or an edit touched); None: all.
        """
        if folders is None:
            self._siblings.clear()
            self._scan_listing = None  # what the last verify listed may be out of date now
        else:
            touched = set(folders)
            for key in [k for k in self._siblings if k[0] in touched or k[1] in touched]:
                del self._siblings[key]
            if self._scan_listing is not None:
                for folder in touched:
                    self._scan_listing.pop(folder, None)
        self.structural_by_origin = None
        self.actions_by_origin = None

    def add_items(self, items: list[MediaItem], paths: Iterable[Path], *, apply_edits: bool = True) -> None:
        # only the folders of the new items changed for the listings (the rest of the session is untouched)
        self.invalidate_caches({f for i in items for f in (i.source.parent, i.scope_root) if f is not None})
        if apply_edits:
            self._load_edits(items)
        self.items.extend(items)
        for path in paths:
            if path not in self.input_paths:
                self.input_paths.append(path)

    def analyze(
        self, *, cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
        on_item: Callable[[MediaItem], None] | None = None,
    ) -> bool:
        """Analyse every item; keep user names and inclusion overrides (also when cancelled: False)."""
        self._ctx = None
        self.invalidate_caches()
        self._previous_status.clear()
        self._conflicts.clear()
        if self.mode is Mode.PLEX:
            done = analyze_plex(self.items, self.settings, self._context().parser,
                                cancel=cancel, progress=progress, on_item=on_item)
            self._apply_manual_names(self.items)
            self._apply_ignores(self.items)
            return done
        done = analyze_items(self.items, self._context(), cancel=cancel, progress=progress,
                             on_item=on_item)
        self._reapply_overrides(self.items)
        return done

    def _with_collections(self, items: list[MediaItem]) -> list[MediaItem]:
        """With collections on a film depends on the other films: a partial re-analysis takes
        the whole shortcut (or the drops of the same place)."""
        if not items or not self.settings.collections.active:
            return items
        origins = {i.origin for i in items}
        roots = {i.scope_root for i in items}
        near = {r for r in {i.scope_root for i in self.items} if r is None or any(
            o is None or r == o or r in o.parents or o in r.parents for o in roots)}
        return [i for i in self.items if i.origin in origins and i.scope_root in near]

    def analyze_subset(
        self, items: list[MediaItem], *,
        siblings_cache: dict[tuple[Path, Path | None], list[str]] | None = None,
        cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
        on_item: Callable[[MediaItem], None] | None = None,
    ) -> bool:
        """Analyse only ``items`` (a self-contained part of the session, e.g. whole shortcuts).

        Same result as :meth:`analyze` for those items; the others and the derived caches that belong
        to them are left alone. Outside PLEX mode it falls back to a full :meth:`analyze`.
        """
        if self.mode is not Mode.PLEX:
            return self.analyze(cancel=cancel, progress=progress, on_item=on_item)
        items = self._with_collections(items)
        ids = {i.id for i in items}
        for item_id in ids:  # their old conflicts / statuses describe a state that is gone
            self._conflicts.pop(item_id, None)
            self._previous_status.pop(item_id, None)
        origins = {i.origin for i in items}
        for cache in (self.structural_by_origin, self.actions_by_origin):
            for origin in origins:
                if cache is not None:
                    cache.pop(origin, None)
        if not analyze_plex(items, self.settings, self._context().parser, cancel=cancel,
                            progress=progress, on_item=on_item, siblings_cache=siblings_cache):
            return False
        self._apply_manual_names(items)
        self._apply_ignores(items)
        return True

    def apply_naming(self, naming: NamingSettings, word_separator: str | None = None) -> list[str]:
        """Use ``naming`` (and ``word_separator``) in memory only, nothing is saved, and re-propose
        every target from the already parsed releases. Returns the ids of all items.

        Used for the live preview of the naming dialog; call with the previous values to undo it.
        """
        self.settings.naming = dataclasses.replace(naming)
        if word_separator is not None:
            self.settings.clean.word_separator = word_separator
        self._ctx = None
        # naming does not change the disk: the folder listings (siblings) are kept
        self.structural_by_origin = None
        self.actions_by_origin = None
        self._conflicts.clear()
        if self.mode is Mode.PLEX:
            analyze_plex(self.items, self.settings, self._context().parser, reuse_release=True,
                         siblings_cache=self._siblings)
            self._apply_manual_names(self.items)
            self._apply_ignores(self.items)
        self.pending_check.update(i.id for i in self.items)
        return [i.id for i in self.items]

    def remove(self, ids: Iterable[str], *, with_linked: bool = True) -> None:
        """Drop items and their linked sidecars from the session (disk untouched)."""
        self.invalidate_caches()
        doomed = set(ids)
        by_id = {i.id: i for i in self.items}
        for item_id in list(doomed):
            item = by_id.get(item_id)
            if item is not None and with_linked:
                doomed.update(item.linked_ids)
        self.items = [i for i in self.items if i.id not in doomed]
        for item_id in doomed:
            self.inclusion_overrides.pop(item_id, None)
            self._previous_status.pop(item_id, None)
            self.user_edits.checked.discard(item_id)
            self.user_edits.unchecked_dirs.discard(item_id)
            self.pending_check.discard(item_id)
            self.drop_pins.discard(item_id)
        if self.mode is Mode.PLEX:  # folders of groups that left the list have nothing to do any more
            live = {i.group_id for i in self.items if not i.is_dir}
            self.items = [i for i in self.items if not (i.is_dir and i.group_id and i.group_id not in live)]
        for item in self.items:
            item.linked_ids = [s for s in item.linked_ids if s not in doomed]
            if item.parent_id in doomed:
                item.parent_id = None

    def clear_drops(self) -> None:
        """Empty the Drops list: dropped items (and sidecars) leave, re-listed shortcut items are unpinned
        (they stay in their shortcut)."""
        self.remove([i.id for i in self.items if i.origin is None])
        self.drop_pins.clear()
        self.input_paths = []

    def discard_manual_changes(self, ids: Iterable[str]) -> None:
        """Forget user names and inclusion overrides of items (and sidecars); re-analyse after."""
        by_id = {i.id: i for i in self.items}
        targets: set[str] = set()
        for item_id in ids:
            item = by_id.get(item_id)
            if item is not None:
                targets.add(item_id)
                targets.update(item.linked_ids)
        for item_id in targets:
            by_id[item_id].user_name = None
            by_id[item_id].content_override = None
            self.inclusion_overrides.pop(item_id, None)
        self._remember(by_id[i] for i in targets)

    def clear(self) -> None:
        self.invalidate_caches()
        self.items = []
        self.input_paths = []
        self.drop_pins.clear()
        self.inclusion_overrides.clear()
        self._previous_status.clear()
        self.loaded_origins.clear()
        self.stale_origins.clear()
        self.added_missing.clear()
        self.pending_by_origin = {}
        self.user_edits.clear()
        self.pending_check.clear()

    def remove_origin(self, origin: str) -> None:
        """Drop every item that came from the shortcut ``origin`` (disk untouched)."""
        self.loaded_origins.discard(origin)
        self.stale_origins.discard(origin)
        self.added_missing.discard(origin)
        self.remove([i.id for i in self.items if i.origin == origin])

    # -- views -------------------------------------------------------------------------------
    def primary_items(self) -> list[MediaItem]:
        return [i for i in self.items if i.parent_id is None]

    def linked(self, item: MediaItem) -> list[MediaItem]:
        by_id = {i.id: i for i in self.items}
        return [by_id[s] for s in item.linked_ids if s in by_id]

    def counts(self) -> dict[str, int]:
        rows = self.primary_items()
        count = lambda *statuses: sum(1 for i in rows if i.status in statuses)  # noqa: E731
        return {
            "total": len(rows),
            "ready": count(ItemStatus.READY),
            "review": count(ItemStatus.REVIEW),
            "error": count(ItemStatus.ERROR, ItemStatus.CONFLICT),
            "unchanged": count(ItemStatus.UNCHANGED),
            "excluded": count(ItemStatus.EXCLUDED),
        }

    # -- manual edits ------------------------------------------------------------------------
    def _fingerprint(self, item: MediaItem) -> tuple:
        return (item.proposed_name, item.user_name, item.target_path, item.status, item.included,
                tuple(item.warnings), tuple(item.errors))

    def set_user_name(self, item_id: str, name: str | None) -> list[MediaItem]:
        """Set (or clear) the manual name; return every item whose proposal changed."""
        item = next((i for i in self.items if i.id == item_id), None)
        if item is None:
            return []
        if self.mode is Mode.PLEX:
            return self._set_user_name_plex(item, name)
        clean = (name or "").strip()
        if clean:
            clean = sanitize_component(clean, portable=self.settings.clean.portable_names,
                                       colon_replacement=self.settings.clean.colon_replacement)
        before = {i.id: self._fingerprint(i) for i in self.items}
        item.user_name = clean or None
        self._remember([item])
        refresh_item_proposal(item, self.items, self._context())
        self._fix_status_after_rename(item)
        affected = [item, *self.linked(item)]
        self._reapply_overrides(self.items)
        changed = [i for i in self.items if self._fingerprint(i) != before[i.id]]
        for extra in affected:
            if extra not in changed:
                changed.append(extra)
        return changed

    def preview_user_name(self, item_id: str, name: str | None) -> list[MediaItem]:
        """Show a manual name at once, without any disk access or plan work (UI thread).

        Only the edited item (and its sidecars) is touched; the full re-analysis is
        :meth:`set_user_name`, run later by the worker. The items are marked as pending a check.
        """
        item = next((i for i in self.items if i.id == item_id), None)
        if item is None:
            return []
        raw = (name or "").strip()
        opts = {"portable": self.settings.clean.portable_names,
                "colon_replacement": self.settings.clean.colon_replacement}
        if item.is_dir and self.mode is Mode.PLEX:
            parts = [sanitize_component(p, **opts) for p in re.split(r"[\\/]+", raw)
                     if p.strip() not in ("", ".", "..")]
            clean = "/".join(parts)
        else:
            clean = sanitize_component(raw, **opts) if raw else ""
        item.user_name = clean or None
        affected = [item]
        if clean and self.mode is Mode.PLEX:
            self._apply_manual_names([item])
            affected.extend(self.linked(item))
        for member in affected:
            self._conflicts.pop(member.id, None)
            self.pending_check.add(member.id)
        return affected

    def _fix_status_after_rename(self, item: MediaItem) -> None:
        if self.mode is Mode.ORGANIZE or item.status not in (ItemStatus.READY, ItemStatus.UNCHANGED):
            return
        same = _nfc(item.final_name) == _nfc(item.source.name)
        item.status = ItemStatus.UNCHANGED if same else ItemStatus.READY

    def set_included(self, item_id: str, value: bool) -> None:
        """Manually include/exclude an item (a main item carries its sidecars along)."""
        item = next((i for i in self.items if i.id == item_id), None)
        if item is None:
            return
        self.inclusion_overrides[item_id] = value
        self._apply_flag(item, value)
        for sidecar in self.linked(item):
            self.inclusion_overrides.pop(sidecar.id, None)
            self._apply_flag(sidecar, value)

    def _apply_flag(self, item: MediaItem, value: bool) -> None:
        if value:
            if item.status is ItemStatus.ERROR or item.errors:
                return
            item.included = True
            if item.status is ItemStatus.EXCLUDED:
                item.status = self._previous_status.pop(item.id, None) or self._fallback_status(item)
        else:
            if item.status in _TOGGLEABLE:
                self._previous_status[item.id] = item.status
                item.status = ItemStatus.EXCLUDED
            item.included = False

    def _fallback_status(self, item: MediaItem) -> ItemStatus:
        if item.target_path is None and _nfc(item.final_name) == _nfc(item.source.name):
            return ItemStatus.UNCHANGED
        low = item.confidence < self.settings.review_threshold
        return ItemStatus.REVIEW if low else ItemStatus.READY

    def _reapply_overrides(self, items: list[MediaItem]) -> None:
        by_id = {i.id: i for i in items}
        ordered = sorted(self.inclusion_overrides.items(),
                         key=lambda kv: by_id[kv[0]].parent_id is not None if kv[0] in by_id else True)
        for item_id, value in ordered:
            item = by_id.get(item_id)
            if item is None:
                continue
            self._apply_flag(item, value)
            if item.parent_id is None:
                for sidecar in self.linked(item):
                    if sidecar.id not in self.inclusion_overrides:
                        self._apply_flag(sidecar, value)

    # -- selection (check boxes) -------------------------------------------------------------
    def item_map(self) -> dict[str, MediaItem]:
        return {i.id: i for i in self.items}

    @staticmethod
    def follows_parent(item: MediaItem, by_id: Mapping[str, MediaItem]) -> bool:
        """A linked sidecar (subtitle, metadata, image) is applied or not together with its video."""
        return item.parent_id is not None and item.parent_id in by_id and item.role in _SIDECAR_ROLES

    def check_owner(self, item: MediaItem, by_id: Mapping[str, MediaItem] | None = None) -> MediaItem:
        """The item that carries the check of ``item`` (its video for a sidecar, else itself)."""
        by_id = by_id if by_id is not None else self.item_map()
        if self.follows_parent(item, by_id):
            return by_id[item.parent_id or ""]
        return item

    def is_checkable(self, item: MediaItem, by_id: Mapping[str, MediaItem] | None = None) -> bool:
        """True when applying ``item`` (with its sidecars) changes something on disk and is allowed."""
        by_id = by_id if by_id is not None else self.item_map()
        owner = self.check_owner(item, by_id)
        if owner.status is ItemStatus.EXCLUDED or owner.content_override == IGNORE:
            return False
        if _changes(owner):
            return True
        return not owner.is_dir and any(
            _changes(by_id[s]) for s in owner.linked_ids if s in by_id)

    def dependents_by_folder(self, by_id: Mapping[str, MediaItem]) -> dict[str, list[MediaItem]]:
        """Folders with a change -> the (non-sidecar) files with a change below them."""
        dirs = {i.source: i.id for i in self.items if i.is_dir and _changes(i)}
        out: dict[str, list[MediaItem]] = {d: [] for d in dirs.values()}
        if not dirs:
            return out
        for item in self.items:
            if item.is_dir or self.follows_parent(item, by_id) or not self.is_checkable(item, by_id):
                continue
            for parent in item.source.parents:
                folder = dirs.get(parent)
                if folder is not None:
                    out[folder].append(item)
        return out

    def is_checked(self, item: MediaItem, by_id: Mapping[str, MediaItem] | None = None, *,
                   dependents: Mapping[str, list[MediaItem]] | None = None,
                   edits: UserEdits | None = None) -> bool:
        """Is ``item`` selected for Apply? (not by default; a folder follows its files unless chosen)."""
        by_id = by_id if by_id is not None else self.item_map()
        owner = self.check_owner(item, by_id)
        edits = edits or self.user_edits
        if owner.id in edits.checked:
            return True
        if not owner.is_dir or owner.id in edits.unchecked_dirs:
            return False
        below = (dependents if dependents is not None else self.dependents_by_folder(by_id)).get(owner.id, [])
        return any(d.id in edits.checked for d in below)

    def set_checked(self, items: Iterable[MediaItem], value: bool) -> None:
        """Check or uncheck items (a sidecar acts on its video); items with nothing to do are ignored."""
        by_id = self.item_map()
        edits = self.user_edits
        touched: list[MediaItem] = []
        for item in items:
            owner = self.check_owner(item, by_id)
            if not self.is_checkable(owner, by_id):
                continue
            if value:
                edits.checked.add(owner.id)
                edits.unchecked_dirs.discard(owner.id)
            else:
                edits.checked.discard(owner.id)
                if owner.is_dir:
                    edits.unchecked_dirs.add(owner.id)
            touched.append(owner)
        edits.version += 1
        self._remember(touched)

    def check_all(self, value: bool, origin_ok: Callable[[MediaItem], bool] | None = None) -> None:
        """Check or uncheck (back to the default) every item of a source."""
        scope = [i for i in self.items if origin_ok is None or origin_ok(i)]
        self._forget_checks(scope)
        if value:  # a folder follows its files; one without any file to rename has its own check
            below = self.dependents_by_folder(self.item_map())
            self.set_checked([i for i in scope if not (i.is_dir and below.get(i.id))], True)

    def _forget_checks(self, items: Iterable[MediaItem]) -> None:
        """Back to unchecked."""
        items = list(items)
        for item in items:
            self.user_edits.checked.discard(item.id)
            self.user_edits.unchecked_dirs.discard(item.id)
        self.user_edits.version += 1
        self._remember(items)

    def accepted_ids(self, origin_ok: Callable[[MediaItem], bool] | None = None, *,
                     only: Iterable[str] | None = None) -> set[str]:
        """Ids Apply would run: checked items of the source, their sidecars, the folders they need.

        A folder runs when the user checked it, or (not unchecked) when a checked file below it does.
        ``only``: as if exactly these items were checked, whatever the user checked.
        """
        by_id = self.item_map()
        edits = None if only is None else UserEdits(
            {self.check_owner(by_id[i], by_id).id for i in only if i in by_id})
        dependents = self.dependents_by_folder(by_id)
        accepted: set[str] = set()
        for item in self.items:
            if (origin_ok is not None and not origin_ok(item)) or self.follows_parent(item, by_id):
                continue
            if not self.is_checkable(item, by_id) or not self.is_checked(
                    item, by_id, dependents=dependents, edits=edits):
                continue
            accepted.add(item.id)
            if not item.is_dir:
                accepted.update(s for s in item.linked_ids if s in by_id)
        return accepted

    def count_pending(self, accepted: set[str]) -> int:
        """Operations of the current plan that will really run for the ``accepted`` items."""
        plan = self.plan
        if plan is None:
            return 0
        return sum(1 for op in plan.operations
                   if op.item_id in accepted and op.selected and not op.is_blocked)

    def count_breakdown(self, accepted: set[str]) -> tuple[int, int]:
        """(files, folders) among the operations counted by :meth:`count_pending`."""
        plan = self.plan
        if plan is None:
            return 0, 0
        by_id = self.item_map()
        files = folders = 0
        for op in plan.operations:
            if op.item_id in accepted and op.selected and not op.is_blocked:
                item = by_id.get(op.item_id or "")
                if item is not None and item.is_dir:
                    folders += 1
                else:
                    files += 1
        return files, folders

    def user_edits_snapshot(self) -> dict[str, object]:
        """The user's choices keyed by source path (what a later step will persist)."""
        by_id = self.item_map()
        path = lambda ids: sorted(str(by_id[i].source) for i in ids if i in by_id)  # noqa: E731
        return {
            "content_types": {str(i.source): i.content_override for i in self.items
                              if i.content_override is not None},
            "names": {str(i.source): i.user_name for i in self.items if i.user_name},
            "checked": path(self.user_edits.checked),
            "unchecked_dirs": path(self.user_edits.unchecked_dirs),
        }

    # -- plan --------------------------------------------------------------------------------
    def build_plan(self, item_filter: Callable[[MediaItem], bool] | None = None, *,
                   cancel: Callable[[], bool] | None = None,
                   listing: dict[Path, dict[str, str]] | None = None,
                   probe: _Probe | None = None) -> OperationPlan:
        """Plan of the items accepted by ``item_filter`` (default: all of them).

        A filtered plan only holds the operations, sidecars and folder operations of those items.
        ``cancel`` (polled between operations) aborts the pass with :class:`PlanCancelled`.
        """
        items = list(self.items) if item_filter is None else [i for i in self.items if item_filter(i)]
        plan = build_plan(items, self.mode, self.settings, cancel=cancel, listing=listing, probe=probe)
        inputs = self.input_paths
        if self.mode is Mode.PLEX:  # bookmarks are never removed, even when emptied
            inputs = [*self._scope_roots(), *(Path(b) for b in self.settings.bookmarks)]
        plan.protected_dirs = protected_dirs_for(inputs, self.settings)
        return plan

    # -- PLEX mode: scope, bookmarks, verify -------------------------------------------------
    def _scope_roots(self) -> list[Path]:
        roots: list[Path] = []
        for item in self.items:
            root = item.scope_root or item.source.parent
            if root not in roots:
                roots.append(root)
        return roots

    @property
    def bookmarks(self) -> list[str]:
        return list(self.settings.bookmarks)

    def set_bookmarks(self, bookmarks: Iterable[str | Path]) -> None:
        """Replace the bookmarks (absolute, de-duplicated) and persist the settings."""
        out: list[str] = []
        for b in bookmarks:
            text = str(Path(b).expanduser().absolute())
            if text not in out:
                out.append(text)
        self.settings.bookmarks = out
        save_settings(self.settings, self.settings_file)

    def add_bookmark(self, path: str | Path) -> None:
        self.set_bookmarks([*self.settings.bookmarks, str(path)])

    def remove_bookmark(self, path: str | Path) -> None:
        target = str(Path(path).expanduser().absolute())
        self.set_bookmarks([b for b in self.settings.bookmarks if b != target])
        self._index_call("forget", lambda idx: idx.forget(target))

    def add_paths(
        self, paths: Iterable[str | Path], *, cancel: threading.Event | None = None,
        progress: Callable[[int], None] | None = None, allow_exceed_limit: bool = False,
        on_path: Callable[[Path, bool], None] | None = None,
        origins: Mapping[Path, str] | None = None,
        on_batch: Callable[[str | None, list[MediaItem]], None] | None = None,
    ) -> ScanResult:
        """Scan dropped files/folders (scope = their parent) and add them; analysis is up to the caller.

        ``on_batch(origin, items)``: the items found so far, while scanning (streaming; see scanner).

        ``origins`` maps a path to the shortcut it belongs to (new items found in a shortcut);
        any other path is a drop (origin None).
        """
        total = ScanResult()
        known = self._known_reals()  # once per drop; grown with each scan's new items
        by_real: dict[str, MediaItem] | None = None  # for the duplicates of a drop, built on demand
        for raw in paths:
            path = Path(raw).expanduser().absolute()
            origin = (origins or {}).get(path)
            path = on_disk_path(path)  # an SMB share lists NFD names, a drop hands out NFC ones
            result = scan([path], self.settings, Mode.PLEX, existing_real=known, cancel=cancel,
                          progress=progress, allow_exceed_limit=allow_exceed_limit, on_path=on_path,
                          on_batch=(None if on_batch is None
                                    else lambda items, o=origin: on_batch(o, items)))
            if result.limit_exceeded and not allow_exceed_limit:
                total.limit_exceeded = True  # nothing is added: the caller asks, then retries
                continue
            self._real_sources.update(result.reals)
            known.update(result.reals.values())
            for item in result.items:
                item.scope_root = path.parent
                item.origin = origin
            total.items.extend(result.items)
            total.skipped.extend(result.skipped)
            total.duplicates.extend(result.duplicates)
            total.duplicate_reals.update(result.duplicate_reals)
            if origin is None and result.duplicates:  # a drop of what a shortcut already lists: pin it
                if by_real is None:
                    by_real = self._known_items()
                for dup in result.duplicates:
                    existing = by_real.get(result.duplicate_reals.get(dup, ""))
                    if existing is not None and existing.origin is not None and existing.id not in self.drop_pins:
                        self.drop_pins.add(existing.id)
                        total.pinned_ids.append(existing.id)
            total.warnings.extend(result.warnings)
            total.limit_exceeded = total.limit_exceeded or result.limit_exceeded
            if result.items:
                self.add_items(result.items, [] if origin else [path])
        return total

    def _known_reals(self) -> set[str]:
        """Real paths of the session items without touching the disk (memo, else the source as is)."""
        get = self._real_sources.get
        return {get(i.source) or str(i.source) for i in self.items}

    def _known_items(self) -> dict[str, MediaItem]:
        """``{real path: item}`` of the session without touching the disk (memo, else the source as is)."""
        get = self._real_sources.get
        return {get(i.source) or str(i.source): i for i in self.items}

    def _container_dirs(self) -> set[Path]:
        roots = self.settings.roots
        return {Path(r).expanduser().absolute()
                for r in (roots.movies, roots.tv, roots.downloads, roots.staging) if r}

    def verify(self, bookmarks: Iterable[str | Path] | None = None, *,
               cancel: threading.Event | None = None,
               on_path: Callable[[Path, bool], None] | None = None,
               on_item: Callable[[MediaItem], None] | None = None,
               progress: Callable[[int, int], None] | None = None,
               on_partial: Callable[[str, list[RowNode], bool], None] | None = None,
               on_stage: Callable[[str], None] | None = None,
               preview_progress: Callable[[int, int], None] | None = None) -> VerifyResult:
        """Scan the bookmarks (folder included) and add every media group found, compliant ones too.

        ``on_partial(origin, rows, flush)`` streams a shortcut not loaded yet (see
        :meth:`stream_analysis`): rows of "Analyzing…" files while scanning, then the analysed rows
        of each chunk; ``flush`` marks the end of the chunks. The final analysis below is unchanged
        and alone decides the session state. ``preview_progress(done, total)`` reports those chunks
        (a phase of its own: ``progress`` reports the final analysis).

        A shortcut listed from a stale cache (see :attr:`stale_origins`) is analysed again here.

        The items get the bookmark as ``origin`` (an item already listed as a drop takes it). The
        result still counts the groups to rename and the compliant ones. A bookmark folder is itself
        analysed (scope = its parent) so it can be renamed when it is a release folder; a container
        (library root, generic folder) is only scanned for its contents.
        """
        out = VerifyResult()
        self.invalidate_caches()
        parser = self._context().parser
        reals: dict[Path, str] = {}
        known = self._known_items()
        listing: dict[Path, dict[str, str]] = {}
        containers = self._container_dirs()

        current_files = 0
        #: per verified shortcut: the freshly analysed items, the folder listings of that scan, and
        #: whether the verify changed the session's items of it (added, reassigned, markers dropped)
        fresh_items: dict[str, list[MediaItem]] = {}
        warms: dict[str, dict[tuple[Path, Path | None], list[str]]] = {}
        touched: set[str] = set()

        def seen(path: Path, is_dir: bool) -> None:
            nonlocal current_files
            if is_dir:
                out.folders_scanned += 1
            else:
                out.files_scanned += 1
                current_files += 1
            if on_path is not None:
                on_path(path, is_dir)

        for raw in (self.settings.bookmarks if bookmarks is None else bookmarks):
            folder = Path(raw).expanduser().absolute()
            if not folder.exists() or not self.is_origin_available(str(folder)):
                out.missing.append(str(folder))
                out.records[str(folder)] = ShortcutRecord(last_verified=now_iso(), missing=True)
                continue
            if not folder.is_dir():
                out.skipped.append(f"{folder}: not a folder")
                continue
            container = folder in containers or is_generic_folder(folder.name)
            if self._drop_alerts([folder]) or str(folder) in self.stale_origins:
                touched.add(str(folder))  # markers dropped / cache of another configuration: re-analysed below
            if str(folder) in self.loaded_origins:  # refresh: what left the disk leaves the list
                self.remove([i.id for i in self.items
                             if i.origin == str(folder) and not os.path.lexists(i.source)])
                known = self._known_items()
            current_files = 0
            streaming = on_partial is not None and str(folder) not in self.loaded_origins
            batches = 0

            def batch(items: list[MediaItem], origin: str = str(folder)) -> None:
                nonlocal batches
                batches += 1
                on_partial(origin, self.pending_rows(items, origin), False)  # type: ignore[misc]

            result = scan([folder], self.settings, Mode.PLEX, cancel=cancel, allow_exceed_limit=True,
                          folder_behavior="contents" if container else "both", on_path=seen,
                          on_batch=batch if streaming else None)
            out.folders += 1
            listing.update(result.listing)
            if result.limit_exceeded:  # defensive: shortcuts are scanned without limit
                out.truncated = True
                out.warnings.append(f"{folder}: scan truncated at {self.settings.scan.max_items} items")
            out.warnings.extend(result.warnings)
            out.skipped.extend(f"{s.path} ({s.reason})" for s in result.skipped)
            origin = str(folder)
            self.edits_store.purge_under(folder)
            for item in result.items:
                item.scope_root = folder if container else folder.parent
            self._load_edits(result.items)
            warm: dict[tuple[Path, Path | None], list[str]] = {}  # folder listings shared by the passes
            if streaming and (batches or len(result.items) >= PROGRESSIVE_MIN_ITEMS):
                if not self.stream_analysis(result.items, [folder], origin=str(folder), cancel=cancel,
                                            on_partial=on_partial,  # type: ignore[arg-type]
                                            siblings_cache=warm, progress=preview_progress):
                    break
            if not analyze_plex(result.items, self.settings, parser, cancel=cancel,
                                progress=progress, on_item=on_item, siblings_cache=warm):
                break
            fresh_items[origin] = result.items
            warms[origin] = warm
            self._apply_manual_names(result.items)
            self._apply_ignores(result.items)
            groups: dict[str, list[MediaItem]] = {}
            for item in result.items:
                if item.group_id is not None:
                    groups.setdefault(item.group_id, []).append(item)
            record = ShortcutRecord(last_verified=now_iso())
            for members in groups.values():
                needs_rename = any(_changes(m) or m.status is ItemStatus.ERROR for m in members)
                if needs_rename:
                    record.to_rename += 1
                    record.pending.extend(
                        _relative(m.source, folder) for m in members
                        if _changes(m) or m.status is ItemStatus.ERROR)
                else:
                    out.compliant += 1
                    record.compliant += 1
                fresh = False
                for m in members:
                    real = result.reals.get(m.source) or _real_of(m.source, reals)
                    self._real_sources[m.source] = real
                    existing = known.get(real)
                    if existing is None:
                        m.origin = origin
                        known[real] = m
                        out.added.append(m)
                        fresh = True
                        touched.add(origin)
                    elif existing.origin is None:  # dropped earlier: it now belongs to the shortcut
                        existing.origin = origin
                        self.drop_pins.add(existing.id)  # it stays in Drops
                        fresh = True
                        touched.add(origin)
                if fresh and needs_rename:
                    out.to_rename[origin] = out.to_rename.get(origin, 0) + 1
            for m in result.items:  # ignored items stay listed (greyed), whatever their group
                real = result.reals.get(m.source) or _real_of(m.source, reals)
                if m.ignored and real not in known:
                    m.origin = origin
                    known[real] = m
                    out.added.append(m)
                    touched.add(origin)
            listed = {id(m) for m in out.added}
            blanks: dict[str, CacheRow] = {}  # scanned, not listed (e.g. loose files): no item to cache
            for m in result.items:
                if id(m) not in listed:
                    rel = _relative(m.source, folder)
                    if m.is_dir:
                        size, mtime = 0, 0
                    elif m.size is not None and m.mtime is not None:  # the scan's own lstat
                        size, mtime = m.size, m.mtime
                    else:
                        try:
                            st = os.lstat(m.source)
                        except OSError:
                            continue
                        size, mtime = st.st_size, st.st_mtime_ns
                    blanks[rel] = CacheRow(rel, m.is_dir, size, mtime)
            self._cache_blanks[origin] = blanks
            self.loaded_origins.add(origin)
            record.files_scanned = current_files
            record.pending = sorted(set(record.pending))
            out.records[origin] = record
        if out.added:
            self.add_items(out.added, [])
        if self.mode is Mode.PLEX and touched:
            self._reanalyze_verified(touched, fresh_items, warms, cancel=cancel, progress=progress,
                                     on_item=on_item, on_stage=on_stage)
        self._scan_listing = listing or None
        if self.mode is Mode.PLEX and out.records:
            if on_stage is not None:
                on_stage(STAGE_SAVING)
            done = [o for o, r in out.records.items() if not r.missing]
            if cancel is not None and cancel.is_set():  # a stale shortcut may be half re-analysed: not saved
                done = [o for o in done if o not in self.stale_origins]
            self.stale_origins.difference_update(done)  # analysed again under the current configuration
            self.save_analysis_cache(done)
        return out

    def _reanalyze_verified(
        self, touched: set[str], fresh_items: dict[str, list[MediaItem]],
        warms: dict[str, dict[tuple[Path, Path | None], list[str]]], *,
        cancel: threading.Event | None, progress: Callable[[int, int], None] | None,
        on_item: Callable[[MediaItem], None] | None, on_stage: Callable[[str], None] | None,
    ) -> None:
        """Bring the analysis of the session up to date after a verify, doing as little as possible.

        A verified shortcut whose items are exactly the objects just analysed needs nothing more. For
        the others (a refresh merging into items already loaded) only the items under the verified
        folders are analysed again; the whole session is analysed only when another loaded shortcut
        is nested inside a verified folder or contains one.
        """
        stale = []
        for origin in sorted(touched & fresh_items.keys()):
            ids = {id(i) for i in fresh_items[origin]}
            if not all(id(i) in ids for i in self.items if i.origin == origin):
                stale.append(origin)
        if not stale:
            return
        if on_stage is not None:
            on_stage(STAGE_UPDATING)
        verified = [Path(o) for o in fresh_items]
        nested = any(
            other != folder and (other.is_relative_to(folder) or folder.is_relative_to(other))
            for folder in verified for other in map(Path, self.loaded_origins))
        if nested:
            self.analyze(cancel=cancel, progress=progress, on_item=on_item)
            return
        folders = [Path(o) for o in stale]
        subset = [i for i in self.items if any(i.source.is_relative_to(f) for f in folders)]
        warm: dict[tuple[Path, Path | None], list[str]] = {}
        for origin in stale:
            warm.update(warms[origin])
        self.analyze_subset(subset, siblings_cache=warm, cancel=cancel, progress=progress,
                            on_item=on_item)

    def stream_analysis(
        self, items: list[MediaItem], bases: Iterable[Path], *, origin: str | None,
        on_partial: Callable[[str | None, list[RowNode], bool], None],
        cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
        siblings_cache: dict[tuple[Path, Path | None], list[str]] | None = None,
    ) -> bool:
        """Phase 2 of a progressive listing: analyse independent chunks of freshly scanned ``items``.

        A chunk is a top-level folder under one of ``bases`` (see :func:`plan_chunks`). Each is
        analysed on a private deep copy, so neither ``items`` nor the session is touched and what is
        emitted is an immutable snapshot (``on_partial(origin, rows, False)``; ``(origin, [], True)``
        at the end). Only a preview: the full analysis that follows gives the final state.
        False when cancelled.
        """
        parser = self._context().parser
        total, done = len(items), 0
        for chunk in plan_chunks(items, bases, self.settings, parser):
            copies = copy.deepcopy(chunk)
            if not analyze_plex(copies, self.settings, parser, cancel=cancel,
                                siblings_cache=siblings_cache):
                return False
            self._apply_manual_names(copies)
            self._apply_ignores(copies)
            for item in copies:
                item.origin = origin
            on_partial(origin, self.tree(copies), False)
            done += len(chunk)
            if progress is not None:
                progress(done, total)
        on_partial(origin, [], True)
        return True

    def origin_counts(self, origin: str) -> tuple[int, list[str]]:
        """(groups to rename, relative paths to rename) among the loaded items of a shortcut."""
        folder = Path(origin)
        groups: dict[str, list[MediaItem]] = {}
        for item in self.items:
            if item.origin == origin and item.group_id is not None:
                groups.setdefault(item.group_id, []).append(item)
        count, pending = 0, []
        for members in groups.values():
            todo = [m for m in members if _changes(m) or m.status is ItemStatus.ERROR]
            if todo:
                count += 1
                pending.extend(_relative(m.source, folder) for m in todo)
        return count, sorted(set(pending))

    def set_content_type(self, item_id: str, value: str | None) -> list[MediaItem]:
        """Set (or clear with None) the content type of a video and re-analyse its group."""
        return self.set_content_types([item_id], value)

    def set_content_types(self, item_ids: Iterable[str], value: str | None) -> list[MediaItem]:
        """Set the content type of several videos; each affected group is re-analysed once.

        Returns the items of the affected groups whose proposal changed. Only those groups are
        compared and re-analysed (no pass over the whole list per call).
        """
        scope_only = value is not None and value.startswith("@")
        if value is not None and not scope_only and not is_valid_override(value):
            raise ValueError(f"unknown content type: {value!r}")
        if scope_only and not is_valid_override("trailer" + value):
            raise ValueError(f"unknown extra scope: {value!r}")
        wanted = set(item_ids)
        chosen = [i for i in self.items if i.id in wanted]
        if scope_only:  # "@season": keep the category of each extra, only its scope changes
            chosen = [i for i in chosen if i.media_type is MediaType.EXTRA]
        if not chosen:
            return []
        if scope_only:
            assert value is not None
            wanted_values = {i.id: f"{self._extra_base(i)}{value}" for i in chosen}
        else:
            wanted_values = {i.id: value for i in chosen}
        if self.mode is not Mode.PLEX:
            for item in chosen:
                item.content_override = wanted_values[item.id]
            self._remember(chosen)
            return []
        by_group: dict[str, list[MediaItem]] = {}
        needed = {i.group_id for i in chosen if i.group_id is not None}
        for i in self.items:
            if i.group_id in needed:
                by_group.setdefault(i.group_id, []).append(i)
        groups: list[list[MediaItem]] = []
        seen: set[str] = set()
        for item in chosen:
            if item.group_id is None:
                groups.append([item])
            elif item.group_id not in seen:
                seen.add(item.group_id)
                groups.append(by_group[item.group_id])
        scope = self._with_collections([i for g in groups for i in g])
        before = {i.id: self._fingerprint(i) for i in scope}
        for item in chosen:
            item.content_override = wanted_values[item.id]
            item.user_name = None  # the name follows the new type
        self._remember(chosen)
        for group in groups:
            for member in group:  # the conflicts of the old name are void; the new ones are unknown yet
                self._conflicts.pop(member.id, None)
                self.pending_check.add(member.id)
            self._reanalyze_group(group=group)
        if value == IGNORE:
            self._apply_ignores(self.items)
        changed = [i for i in scope if self._fingerprint(i) != before[i.id]]
        self.pending_check.update(i.id for i in changed)
        return changed

    @staticmethod
    def _extra_base(item: MediaItem) -> str:
        """Category key of an extra: the user's choice (without scope), else the detected one."""
        base = split_override(item.content_override)[0]
        if base is not None and base != IGNORE:
            return base
        return (item.extra.category if item.extra is not None else ExtraCategory.OTHER).value

    def _group_of(self, item: MediaItem) -> list[MediaItem]:
        group = [i for i in self.items if item.group_id is not None and i.group_id == item.group_id]
        return group or [item]

    def _reanalyze_group(self, item: MediaItem | None = None, *,
                         group: list[MediaItem] | None = None) -> None:
        """Re-run the in-place analysis on one group; names are not parsed again, only the override changed.

        Its neighbours follow only when their collections depend on what changed."""
        if group is None:
            group = self._group_of(item)
        try:
            analyze_plex(group, self.settings, self._context().parser, reuse_release=True,
                         siblings_cache=self._siblings, partial=True)
        except NeighboursNeeded:
            group = self._with_collections(group)
            analyze_plex(group, self.settings, self._context().parser, reuse_release=True,
                         siblings_cache=self._siblings)
        self._apply_manual_names(group)
        self._apply_ignores(group)

    def _set_user_name_plex(self, item: MediaItem, name: str | None) -> list[MediaItem]:
        """PLEX mode: a manual name replaces the target name (a folder takes a path below its parent)."""
        raw = (name or "").strip()
        opts = {"portable": self.settings.clean.portable_names,
                "colon_replacement": self.settings.clean.colon_replacement}
        if item.is_dir:
            parts = [sanitize_component(p, **opts) for p in re.split(r"[\\/]+", raw)
                     if p.strip() not in ("", ".", "..")]
            clean = "/".join(parts)
        else:
            clean = sanitize_component(raw, **opts) if raw else ""
        group = self._group_of(item)
        before = {i.id: self._fingerprint(i) for i in group}
        item.user_name = clean or None
        self._remember([item])
        self._reanalyze_group(group=group)
        changed = [i for i in group if self._fingerprint(i) != before[i.id]]
        for extra in (item, *self.linked(item)):
            if extra not in changed:
                changed.append(extra)
        return changed

    def _apply_manual_names(self, items: list[MediaItem]) -> None:
        """Re-apply the user's names over the computed targets (videos and folders, then sidecars)."""
        named = [i for i in items if i.user_name and i.status is not ItemStatus.EXCLUDED
                 and i.content_override != IGNORE]
        for item in sorted(named, key=lambda i: i.parent_id is not None):
            if item.is_dir:
                target = item.source.parent / item.user_name
            else:
                target = (item.target_path or item.source).parent / item.user_name
            self._set_target(item, target)
            if not item.is_dir:
                for sidecar in self.linked(item):
                    if not sidecar.user_name:
                        self._set_target(sidecar, build_sidecar_target(target, sidecar))

    @staticmethod
    def _set_target(item: MediaItem, target: Path) -> None:
        item.target_path = target
        item.proposed_name = target.name
        item.errors = []
        item.included = True
        item.status = ItemStatus.UNCHANGED if _nfc(str(target)) == _nfc(str(item.source)) else ItemStatus.READY

    def fix_errors(self, ids: Iterable[str]) -> list[MediaItem]:
        """Solve what can be among ``ids``, in the list only: new names for the clashing files (then checked
        with the disk), dropped files that vanished leave the list. Returns the items renamed.

        Shortcuts whose content changed on disk are read again by :meth:`verify`, not here.
        """
        wanted = set(ids)
        for item in [i for i in self.items if i.id in wanted and repair_of(i) == REFRESH and i.origin is None]:
            self._drop_alerts([item.source])
            if os.path.lexists(item.source):
                self.set_user_name(item.id, item.user_name)  # analysed again
            else:
                self.remove([item.id])
        changed: dict[str, MediaItem] = {}
        for _ in range(4):  # a video first, then what still clashes among the files that follow it
            plan = self.refresh_plan(use_scan_listing=False)
            by_id = self.item_map()
            clashing = [(op, by_id[op.item_id]) for op in plan.operations
                        if op.item_id in wanted and op.item_id in by_id and repair_of(by_id[op.item_id]) == RENAME]
            owners = {item.id for _op, item in clashing}
            clashing = [(op, item) for op, item in clashing if item.parent_id not in owners]
            if not clashing:
                break
            clashing.sort(key=lambda pair: -(pair[1].size or 0))
            kept: set[str] = set()
            for op, item in clashing:
                if not op.is_blocked:  # failed at the last Apply, free since
                    self._drop_alerts([item.source])
                    self.set_user_name(item.id, item.user_name)
                    continue
                key = _nfc(str(op.target)).casefold()
                alone = all(c.kind is ConflictKind.DUPLICATE_TARGET for c in op.conflicts if c.blocking)
                holders = [o for o in plan.operations if o.op_type is not OpType.DELETE and o is not op
                           and _nfc(str(o.target)).casefold() == key]
                if alone and key not in kept and all(o.item_id in owners for o in holders):
                    kept.add(key)  # the biggest file keeps the name
                    continue
                self._drop_alerts([item.source])
                op.target = free_target(plan, op, item)  # taken from now on
                for fixed in self.set_user_name(item.id, op.target.name):
                    changed[fixed.id] = fixed
        return [i for i in self.items if i.id in changed]

    # -- PLEX mode: plan, apply, undo --------------------------------------------------------
    def _clear_conflicts(self) -> None:
        by_id = {i.id: i for i in self.items}
        for item_id, (status, message) in self._conflicts.items():
            item = by_id.get(item_id)
            if item is not None:
                item.status = status
                item.errors = [e for e in item.errors if e != message]
        self._conflicts.clear()

    def refresh_plan(self, *, cancel: Callable[[], bool] | None = None,
                     use_scan_listing: bool = True,
                     origins: set[str | None] | None = None) -> OperationPlan:
        """Rebuild the plan (read-only), flag conflicting items and cache ``pending_count``.

        ``origins``: None re-plans every item (disk probes for all of them). Otherwise only the items
        whose origin is in ``origins`` (None = drops) are planned against the disk, plus the origins
        never planned or whose items changed since their last plan; the operations of the others are
        reused and only their collisions with the new ones are rechecked, in memory.
        ``cancel`` is polled between operations: :class:`PlanCancelled` is raised and the previous
        plan stays in place (the caller has a newer request to run).
        ``use_scan_listing`` answers the existence checks from the folders the last verify listed (no
        disk call) as long as that listing is valid: it is dropped when the items or the disk change
        (:meth:`invalidate_caches`) and once a plan check has completed with it, so a later check goes
        back to the disk. A cancelled check keeps it for the one that replaces it.
        """
        with self._plan_lock:
            listing = self._scan_listing if use_scan_listing else None
            plan = self._refresh_plan_locked(cancel, listing, origins)
            if listing is not None and self._scan_listing is listing:
                self._scan_listing = None
            return plan

    @staticmethod
    def _plan_fingerprint(item: MediaItem) -> tuple:
        return (item.id, item.source, item.target_path, item.proposed_name, item.user_name, item.included,
                tuple(item.errors), tuple(item.warnings), item.confidence, item.media_type, item.role,
                item.parent_id, item.scope_root, item.is_dir, tuple(item.linked_ids),
                getattr(item, "ignored", False))

    def _incremental_plan(self, cancel: Callable[[], bool] | None,
                          listing: dict[Path, dict[str, str]] | None,
                          origins: set[str | None] | None) -> OperationPlan:
        """The plan of all items, with the disk probed only for the dirty origins (see refresh_plan)."""
        started = time.perf_counter()
        groups: dict[str | None, list[MediaItem]] = {}
        for item in self.items:
            groups.setdefault(item.origin, []).append(item)
        env = (self.mode, repr(self.settings.roots))
        prints = {o: (env, *(self._plan_fingerprint(i) for i in members)) for o, members in groups.items()}
        dirty = [o for o in groups
                 if origins is None or o in origins or o not in self._origin_plans
                 or self._origin_plans[o].prints != prints[o]]
        clean = [o for o in groups if o not in dirty]
        clean_ops = [op for o in clean for op in self._origin_plans[o].ops]
        fresh = build_group_plans({o: groups[o] for o in dirty}, clean_ops, self.mode, self.settings,
                                  cancel=cancel, listing=listing)  # raises PlanCancelled: nothing stored
        entries = {o: _OriginPlan(prints[o], fresh[o].operations, fresh[o].cleanup_dirs) for o in dirty}
        for o in clean:
            entries[o] = self._origin_plans[o]
        everyone = [op for o in groups for op in entries[o].ops]
        if clean:
            recheck_collisions(clean_ops, everyone)
        self._origin_plans = entries
        plan = OperationPlan(self.mode)
        by_id = {i.id: i for i in self.items}
        index = {i.id: n for n, i in enumerate(self.items)}

        def order(op: Operation) -> tuple:
            item = by_id.get(op.item_id or "")
            if item is None:
                return (1, len(index), 0, 0)
            linked = item.parent_id in by_id and item.role in _SIDECAR_ROLES
            if self.mode is Mode.PLEX:
                return (0, int(linked), index[item.id], 0)
            if not linked:
                return (0, index[item.id], 0, 0)
            parent = by_id[item.parent_id]
            rank = parent.linked_ids.index(item.id) if item.id in parent.linked_ids else 0
            return (0, index[parent.id], 1, rank)

        file_ops: list[Operation] = []
        dir_ops: list[Operation] = []
        for op in everyone:
            item = by_id.get(op.item_id or "")
            (dir_ops if item is not None and item.is_dir else file_ops).append(op)
        file_ops.sort(key=order)
        dir_ops.sort(key=order)
        dir_ops.sort(key=lambda op: -len(op.source.parts))
        plan.operations = file_ops + dir_ops
        union = {d for op in plan.operations for d in op.dirs_to_create}
        plan.dirs_to_create = sorted(union, key=lambda p: (len(p.parts), str(p)))
        plan.cleanup_dirs = sorted({d for o in groups for d in entries[o].cleanup_dirs},
                                   key=lambda p: (-len(p.parts), str(p)))
        inputs = self.input_paths
        if self.mode is Mode.PLEX:  # bookmarks are never removed, even when emptied
            inputs = [*self._scope_roots(), *(Path(b) for b in self.settings.bookmarks)]
        plan.protected_dirs = protected_dirs_for(inputs, self.settings)
        log.debug("incremental plan: %d/%d origins probed in %.1f ms", len(dirty), len(groups),
                  (time.perf_counter() - started) * 1000)
        return plan

    def _refresh_plan_locked(self, cancel: Callable[[], bool] | None,
                             listing: dict[Path, dict[str, str]] | None = None,
                             origins: set[str | None] | None = None) -> OperationPlan:
        started = time.perf_counter()
        saved = dict(self._conflicts)
        self._clear_conflicts()  # the old conflict messages must not leak into the new operations
        try:
            plan = self._incremental_plan(cancel, listing, origins)
        except BaseException:  # cancelled or failed: the previous plan and its conflicts stay in force
            by_id = {i.id: i for i in self.items}
            for item_id, (status, message) in saved.items():
                item = by_id.get(item_id)
                if item is not None and item_id not in self._conflicts:
                    self._conflicts[item_id] = (status, message)
                    item.status = ItemStatus.CONFLICT
                    item.errors = [*item.errors, message]
            raise
        by_id = {i.id: i for i in self.items}
        ops = {op.id: op for op in plan.operations}
        leaving = {_nfc(str(op.source)).casefold(): op for op in plan.selected_ops()}

        def detail(op: Operation, conflict: Conflict) -> str:
            """The message of the planner, completed with the other file involved (read by core.problems)."""
            if conflict.kind is ConflictKind.DUPLICATE_TARGET and conflict.other_op_id in ops:
                return f"{conflict.message} (also wanted by “{ops[conflict.other_op_id].source.name}”)"
            if conflict.kind is ConflictKind.TARGET_EXISTS and leaving.get(
                    _nfc(str(op.target)).casefold(), op) is not op:
                return f"target is the source of another operation: {op.target}"
            return conflict.message

        for op in plan.operations:
            item = by_id.get(op.item_id or "")
            if item is None or not op.selected or not op.is_blocked or item.id in self._conflicts:
                continue
            message = "; ".join([*op.errors, *(detail(op, c) for c in op.conflicts if c.blocking)])
            self._conflicts[item.id] = (item.status, message)
            item.status = ItemStatus.CONFLICT
            item.errors = [*item.errors, message]
        self._reapply_alerts()
        self.pending_count = 0
        self.pending_by_origin = {}
        for op in plan.operations:
            if op.selected and not op.is_blocked:
                self.pending_count += 1
                item = by_id.get(op.item_id or "")
                origin = item.origin if item is not None else None
                self.pending_by_origin[origin] = self.pending_by_origin.get(origin, 0) + 1
        self.plan = plan
        self.structural_by_origin = structural_by_origin(plan, {i.id: i.origin for i in self.items})
        self.actions_by_origin = actions_by_origin(plan, self.items, self.apply_alerts,
                                                   self.structural_by_origin)
        self.pending_check.clear()
        log.debug("refresh_plan: %d operations in %.1f ms", len(plan.operations),
                  (time.perf_counter() - started) * 1000)
        return plan

    def apply(
        self, history: HistoryStore, *, progress: Callable[[int, int, Operation], None] | None = None,
        cancel: threading.Event | None = None,
        item_filter: Callable[[MediaItem], bool] | None = None, defer_cache: bool = False,
    ) -> ExecutionReport:
        """Execute the plan (conflicts are skipped and reported), then update the session.

        ``item_filter`` restricts the run to the items it accepts (e.g. one source): the plan is
        rebuilt from those items only, so nothing of the others (sidecars, folder operations) runs.
        ``defer_cache``: the analysis caches of the touched shortcuts are not written here but left to
        the caller (:meth:`take_cache_origins`, a background job).
        """
        started = time.perf_counter()
        probe = _Probe()  # ONE memo of disk answers for the build, the rebuild and the executor
        plan = self.build_plan(item_filter, probe=probe)
        skipped: dict[str, str] = {}
        bad = self._preflight_disk(plan)  # one listing per folder: what changed since the last scan
        if bad:
            out = set(bad)
            for item, message in bad.values():
                if not item.is_dir:
                    out.update(item.linked_ids)
                skipped[str(item.source)] = message
                if message != MSG_OFFLINE:  # an offline row keeps its offline state, nothing to mark
                    self.apply_alerts[str(item.source)] = (ItemStatus.CONFLICT, message)
                    item.status = ItemStatus.CONFLICT
                    if message not in item.errors:
                        item.errors.append(message)
            plan = self.build_plan(lambda i: i.id not in out and (item_filter is None or item_filter(i)),
                                   probe=probe)
        by_id = self.item_map()
        for origin in {by_id[op.item_id].origin for op in plan.operations if op.item_id in by_id}:
            self._origin_plans.pop(origin, None)  # never reuse operations the executor is about to update
        planned = time.perf_counter()
        report = execute(plan, self.settings, history=history, progress=progress, cancel=cancel,
                         probe=probe, validated=True)
        executed = time.perf_counter()
        report.preflight_skipped = skipped
        self.apply_report(report, defer_cache=defer_cache)
        done = time.perf_counter()
        log.info("apply: plan %.0f ms · renames %.0f ms (%d ops) · post %.0f ms",
                 (planned - started) * 1000, (executed - planned) * 1000, len(report.results),
                 (done - executed) * 1000)
        return report

    def _preflight_disk(self, plan: OperationPlan) -> dict[str, tuple[MediaItem, str]]:
        """Items of ``plan`` whose file is gone or differs from what the app knows (item id -> item, message).

        Compares presence, size and mtime with the library index (else the scanned values of the item),
        with ONE directory listing per parent folder; items of an unreachable volume are not touched.
        """
        by_id = self.item_map()
        items: list[MediaItem] = []
        seen: set[str] = set()
        for op in plan.operations:
            item = by_id.get(op.item_id or "")
            if item is None or item.origin is None or item.id in seen or not op.selected:
                continue
            seen.add(item.id)
            items.append(item)
        bad: dict[str, tuple[MediaItem, str]] = {}
        offline = self.offline_origins(i.origin for i in items)
        by_folder: dict[Path, list[MediaItem]] = {}
        for item in items:
            if item.origin in offline:
                bad[item.id] = (item, MSG_OFFLINE)
            else:
                by_folder.setdefault(item.source.parent, []).append(item)
        known: dict[str, dict[str, tuple[bool, int, int]]] = {}
        rels: dict[str, list[str]] = {}  # only the entries of the planned files are read from the index
        for members in by_folder.values():
            for m in members:
                origin = m.origin or ""
                if not m.is_dir and m.source != Path(origin) and Path(origin) in m.source.parents:
                    rels.setdefault(origin, []).append(str(m.source.relative_to(origin)))
        for origin, wanted_rels in rels.items():
            try:
                known[origin] = self.library_index.entries_for(origin, wanted_rels)
            except (sqlite3.Error, OSError):
                known[origin] = {}
        for folder, members in by_folder.items():
            wanted = {_nfc(m.source.name) for m in members}
            found: dict[str, tuple[bool, int, int]] = {}
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        if _nfc(entry.name) not in wanted:
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                            found[_nfc(entry.name)] = (entry.is_dir(follow_symlinks=False),
                                                       st.st_size, st.st_mtime_ns)
                        except OSError:
                            continue
            except OSError:
                pass
            for m in members:
                now = found.get(_nfc(m.source.name))
                if now is None:
                    bad[m.id] = (m, MSG_MISSING)
                elif not m.is_dir and self._differs(m, now, known):
                    bad[m.id] = (m, MSG_CHANGED)
        return bad

    def _differs(self, item: MediaItem, now: tuple[bool, int, int],
                 known: dict[str, dict[str, tuple[bool, int, int]]]) -> bool:
        size, mtime = item.size, item.mtime
        origin = item.origin or ""
        if origin not in known:
            known[origin] = {}
        if item.source != Path(origin):
            entry = known[origin].get(str(item.source.relative_to(origin))) if Path(origin) in item.source.parents else None
            if entry is not None and not entry[0]:
                size, mtime = entry[1], entry[2]
        return (size is not None and size != now[1]) or (mtime is not None and mtime != now[2])

    def _drop_alerts(self, paths: Iterable[Path]) -> bool:
        """Forget the Apply markers of these paths and of everything below them; True when any went."""
        if not self.apply_alerts:
            return False
        roots = [str(p) for p in paths]
        doomed = [k for k in self.apply_alerts
                  if any(k == r or k.startswith(r + os.sep) for r in roots)]
        for key in doomed:
            del self.apply_alerts[key]
        return bool(doomed)

    def _reapply_alerts(self) -> None:
        """Put the Apply markers back on the rows (an analysis rebuilds statuses and messages)."""
        if not self.apply_alerts:
            return
        for item in self.items:
            alert = self.apply_alerts.get(str(item.source))
            if alert is not None:
                item.status = alert[0]
                if alert[1] not in item.errors:
                    item.errors = [*item.errors, alert[1]]

    @staticmethod
    def last_apply_batch(history: HistoryStore) -> BatchSummary | None:
        """Most recent apply batch that is not undone yet."""
        return next((b for b in history.list_batches() if b.kind == KIND_APPLY and not b.undone), None)

    def undo_last(self, history: HistoryStore, *, cancel: threading.Event | None = None,
                  progress: Callable[[int, int, Operation], None] | None = None) -> ExecutionReport | None:
        """Undo the most recent apply batch that is not undone yet; None when there is none."""
        batch = self.last_apply_batch(history)
        if batch is None:
            return None
        return self.undo_batch(history, batch.id, cancel=cancel, progress=progress)

    def undo_batch(self, history: HistoryStore, batch_id: str, *, cancel: threading.Event | None = None,
                   progress: Callable[[int, int, Operation], None] | None = None) -> ExecutionReport:
        """Undo one given apply batch (blocked operations are skipped and reported)."""
        plan = history.build_undo_plan(batch_id, self.settings)
        self.invalidate_caches()
        report = execute(plan, self.settings, history=history, kind=KIND_UNDO, undo_of=batch_id,
                         cancel=cancel, progress=progress)
        self.apply_report(report)
        return report

    # -- junk-file cleanup -------------------------------------------------------------------
    def cleanup_roots(self) -> list[Path]:
        """Default cleanup roots: the dropped folders and the bookmarks (explicit folders only)."""
        out: list[Path] = []
        for p in [*self.input_paths, *(Path(b) for b in self.settings.bookmarks)]:
            if p.is_dir() and p not in out:
                out.append(p)
        return out

    def cleanup_detect(self, roots: Iterable[str | Path] | None = None, *,
                       cancel: threading.Event | None = None,
                       on_path: Callable[[Path], None] | None = None,
                       allow_volume_root: bool = False) -> CleanupReport:
        """Read-only detection of junk files in ``roots`` (default: list folders and bookmarks).

        ``allow_volume_root`` is passed by the Clean Directory dialog only, after its confirmation.
        """
        chosen = list(roots) if roots is not None else self.cleanup_roots()
        return cleanup_detect(chosen, self.settings, on_path=on_path, cancel=cancel,
                              allow_volume_root=allow_volume_root)

    def cleanup_execute(
        self, report: CleanupReport, selection: Iterable[CleanupCandidate | Path | str] | None,
        action: str | None, history: HistoryStore, *, cancel: threading.Event | None = None,
        progress: Callable[[int, int, Operation], None] | None = None,
    ) -> ExecutionReport | None:
        """Quarantine or delete the selection (one journaled ``cleanup`` batch)."""
        return execute_cleanup(report, selection, self.settings, history, action=action,
                               cancel=cancel, progress=progress)

    def restore_cleanup_batch(self, history: HistoryStore, batch_id: str) -> ExecutionReport:
        """Restore one cleanup batch from the quarantine (the session items are left untouched).

        ``batch_id`` is a full id or a unique prefix of at least 6 characters: an empty, too short
        or ambiguous id raises :class:`~cleanname.core.history.BatchIdError`; a non-cleanup or
        already restored batch raises ``ValueError``. Nothing is ever guessed.
        """
        batch = history.resolve_batch(batch_id)
        if batch.kind != KIND_CLEANUP:
            raise ValueError(f"batch {batch.id} is not a cleanup batch (kind: {batch.kind})")
        if batch.undone:
            raise ValueError(f"batch {batch.id} is already restored")
        plan = history.build_undo_plan(batch.id, self.settings)
        return execute(plan, self.settings, history=history, kind=KIND_UNDO, undo_of=batch.id)

    def auto_cleanup(
        self, history: HistoryStore, *, cancel: threading.Event | None = None,
        progress: Callable[[int, int, Operation], None] | None = None,
        roots: Iterable[Path] | None = None,
    ) -> tuple[CleanupReport, ExecutionReport | None] | None:
        """Automatic mode (before Apply): ``enabled AND auto`` categories on the session roots.

        None when ``cleanup.mode`` is not ``auto``. One separate ``cleanup`` history batch. Items
        whose file left the disk are then dropped from the session (the caller re-analyses).
        ``roots`` restricts the cleanup (default: every session root).
        """
        if self.settings.cleanup.mode != "auto":
            return None
        result = run_auto_cleanup(list(roots) if roots is not None else self.cleanup_roots(), self.settings, history, cancel=cancel,
                                  progress=progress)
        if self.prune_missing():
            self.analyze()  # sidecars may have left: the groups are recomputed
        return result

    def prune_missing(self) -> bool:
        """Drop the items whose file no longer exists (after a cleanup); True when any was dropped."""
        before = len(self.items)
        self._prune_items(set())
        return len(self.items) != before

    def _prune_items(self, gone: set[Path], *, only_in: set[Path] | None = None,
                     skip_ids: set[str] = frozenset()) -> None:  # type: ignore[assignment]
        """Drop the items whose file is gone (``gone``, or no longer on disk).

        ``only_in``: only the items whose folder is among these (or below ``gone``) are checked on the
        disk; ``skip_ids``: items known to exist (just renamed). None: every item is checked.
        """
        offline = self.offline_origins(i.origin for i in self.items)  # never judge an unreachable volume
        flagged = {k for k, (_s, m) in self.apply_alerts.items() if m == MSG_MISSING}  # row stays, with its alert

        def keep(i: MediaItem) -> bool:
            if i.source in gone:
                return False
            if i.origin in offline or str(i.source) in flagged or i.id in skip_ids:
                return True
            if only_in is not None and i.source.parent not in only_in and not any(
                    g in i.source.parents for g in gone):
                return True
            return os.path.lexists(i.source)

        self.items = [i for i in self.items if keep(i)]
        ids = {i.id for i in self.items}
        for item in self.items:
            item.linked_ids = [s for s in item.linked_ids if s in ids]
            if item.parent_id not in ids:
                item.parent_id = None

    def empty_quarantine(self, root: str | Path, history: HistoryStore | None = None):
        """PERMANENT deletion of a root's quarantine; returns (listing, execution report)."""
        return empty_quarantine(root, self.settings, history or HistoryStore())

    def take_cache_origins(self) -> list[str]:
        """Shortcuts whose analysis cache an Apply left to be saved (``defer_cache``), once."""
        origins, self._cache_origins_after = sorted(self._cache_origins_after), set()
        return origins

    def apply_report(self, report: ExecutionReport, *, defer_cache: bool = False) -> None:
        """Move the sources of the done operations to their new paths, then re-analyse (idempotent).

        Only what the report touched is revisited: the folders of the moved files, the items renamed
        and their groups; the other origins keep their listings, analysis and plan.
        """
        if report.batch_id in self._reported:
            return
        self._reported.add(report.batch_id)
        done = [(r.source, r.target) for r in report.results if r.state is OpState.DONE]
        touched_dirs: set[Path] = set()
        for r in report.results:
            touched_dirs.update((r.source.parent, r.target.parent))
        for d in report.removed_dirs:
            touched_dirs.update((d, d.parent))
        for src, dst in done:
            touched_dirs.update((src, dst))  # a renamed folder: its own listing too
        self.invalidate_caches(touched_dirs)
        if report.kind == KIND_APPLY:  # failures stay visible on their rows
            listed = {str(i.source) for i in self.items}
            for r in report.results:
                key = str(r.source)
                if r.state is OpState.DONE:
                    self.apply_alerts.pop(key, None)
                elif r.state is OpState.FAILED and key in listed:
                    self.apply_alerts[key] = (ItemStatus.FAILED, r.message or "Failed")
        by_id = self.item_map()
        moved = {src for src, _dst in done}
        self._forget_checks({o.id: o for o in (self.check_owner(i, by_id) for i in self.items if i.source in moved)}
                            .values())  # done: a later change of its name must be chosen again
        remapped = self._remap_many(done)
        self.edits_store.remap(done)
        if done and self.settings.bookmarks:
            self._index_call("remap", lambda idx: idx.remap_many(done))
        self._remap_bookmarks(report)
        touched_origins = {i.origin for i in self.items if i.id in remapped}
        before = {i.id: i.origin for i in self.items}
        self._prune_items(set(report.removed_dirs), only_in=touched_dirs, skip_ids=remapped)
        after = {i.id for i in self.items}
        touched_origins.update(o for item_id, o in before.items() if item_id not in after)
        batch = self._touched_group(touched_dirs, remapped)
        touched_origins.update(i.origin for i in batch)
        if batch:
            self.analyze_subset(batch, siblings_cache=self._siblings)
        self.refresh_plan(origins=touched_origins)
        if done and self.mode is Mode.PLEX:
            saved = {o for o in self.loaded_origins
                     if any(str(p).startswith(o + os.sep) for pair in done for p in pair)}
            if defer_cache:
                self._cache_origins_after |= saved
            else:
                self.save_analysis_cache(saved)

    def _touched_group(self, folders: set[Path], remapped: set[str]) -> list[MediaItem]:
        """Items to re-analyse after a change of ``folders``: the renamed ones, those standing in a
        touched folder and the other members of their groups."""
        near = [i for i in self.items if i.id in remapped or i.source.parent in folders]
        groups = {i.group_id for i in near if i.group_id}
        near_ids = {i.id for i in near}
        return near + [i for i in self.items if i.id not in near_ids and i.group_id in groups]

    def _remap_bookmarks(self, report: ExecutionReport) -> None:
        """Follow renamed or moved bookmark folders (or their ancestors) and persist the change."""
        current = [Path(b) for b in self.settings.bookmarks]
        moves = [(r.source, r.target) for r in report.results if r.state is OpState.DONE]
        by_source = _index_moves(moves)
        current = [_follow_moves(b, by_source) for b in current]
        if [str(b) for b in current] != list(self.settings.bookmarks):
            moves = [(old, str(new)) for old, new in zip(self.settings.bookmarks, current, strict=True)
                     if old != str(new)]
            self.bookmark_moves.extend(moves)
            for old, new in moves:
                for item in self.items:
                    if item.origin == old:
                        item.origin = new
                if old in self.loaded_origins:
                    self.loaded_origins.discard(old)
                    self.loaded_origins.add(new)
                if old in self.stale_origins:
                    self.stale_origins.discard(old)
                    self.stale_origins.add(new)
            self.set_bookmarks(current)
            for old, new in moves:
                try:
                    self.analysis_cache.forget(old)
                except (sqlite3.Error, OSError):
                    pass
                self._cache_blanks[new] = self._cache_blanks.pop(old, {})
                self._index_call("remap_shortcut", lambda idx, o=old, n=new: idx.remap_shortcut(o, n))

    def take_bookmark_moves(self) -> list[tuple[str, str]]:
        """Bookmarks renamed or moved since the last call (for the persisted shortcut results)."""
        moves, self.bookmark_moves = self.bookmark_moves, []
        return moves

    def _remap_many(self, moves: list[tuple[Path, Path]]) -> set[str]:
        """Follow renames in order, as if each ``(source, target)`` were applied to every item in turn.

        Linear: the moves are indexed by source; an item looks its own path and its ancestors up and
        takes the earliest move (after the last one it took) that applies, until none is left.
        """
        by_source = _index_moves(moves)
        moved: set[str] = set()
        if by_source:
            for item in self.items:
                new = _follow_moves(item.source, by_source)
                if new != item.source:
                    item.source = new
                    moved.add(item.id)
        return moved

    # -- PLEX mode: views --------------------------------------------------------------------
    def tree(self, items: list[MediaItem] | None = None) -> list[RowNode]:
        """Rows by the CURRENT folders: a folder row per directory, files inside it.

        A linked file (extra, sample, sidecar) nests under its main video only when both are in
        the same folder; otherwise it is a row of its own folder. ``items``: rows of a private list
        (a streamed chunk) instead of the session's.
        """
        items = self.items if items is None else items
        files = [i for i in items if not i.is_dir]
        nodes = {i.id: RowNode(i) for i in files}
        owners = self.link_owners(files)
        roots: list[RowNode] = []
        for i in files:
            node = nodes[i.id]
            owner = owners.get(i.id)
            if owner is not None and owner.source.parent == i.source.parent:
                nodes[owner.id].children.append(node)
            else:
                roots.append(node)
        for node in nodes.values():
            node.children.sort(key=lambda n: (n.item.parent_id is None, str(n.item.source).casefold()))
        return self.nest_in_folders(roots, items)

    def pending_rows(self, items: Iterable[MediaItem], origin: str | None,
                     extra_drops: Iterable[Path] = ()) -> list[RowNode]:
        """"Analyzing…" rows of freshly scanned files, already inside their folder rows."""
        snaps = pending_items(items, origin)
        return self.nest_in_folders([RowNode(s) for s in snaps], snaps, extra_drops)

    @staticmethod
    def link_owners(files: list[MediaItem]) -> dict[str, MediaItem]:
        """Linked file id -> the main video it belongs to (sidecar, extra, sample), wherever it is."""
        by_id = {i.id: i for i in files}

        def is_extra(i: MediaItem) -> bool:
            if i.media_type is MediaType.SAMPLE and i.content_override is None:
                return True  # a sample belongs to its movie group, excluded or not
            return i.media_type is MediaType.EXTRA and i.content_override != IGNORE and (
                i.status is not ItemStatus.EXCLUDED)

        def is_main(i: MediaItem) -> bool:
            return (i.media_type in (MediaType.MOVIE, MediaType.EPISODE) and i.parent_id is None
                    and i.content_override != IGNORE and i.status is not ItemStatus.EXCLUDED
                    and i.role.value == "video")

        # a main video of the same folder is preferred: a linked file never crosses folders if it can help it
        mains: dict[tuple[str | None, Path], list[MediaItem]] = {}
        mains_any: dict[str | None, list[MediaItem]] = {}
        for i in files:
            if is_main(i):
                mains.setdefault((i.group_id, i.source.parent), []).append(i)
                mains_any.setdefault(i.group_id, []).append(i)
        out: dict[str, MediaItem] = {}
        for i in files:
            owner = by_id.get(i.parent_id) if i.parent_id else None
            if owner is not None:
                out[i.id] = owner
            elif is_extra(i) and mains_any.get(i.group_id):
                key = (i.release.season, tuple(i.release.episodes)) if i.release else None
                group = sorted(mains.get((i.group_id, i.source.parent)) or mains_any[i.group_id],
                               key=lambda m: str(m.source))
                out[i.id] = next((m for m in group if m.release is not None
                                  and (m.release.season, tuple(m.release.episodes)) == key
                                  and key is not None and key != (None, ())), group[0])
        return out

    def linked_to(self, items: Iterable[MediaItem]) -> list[MediaItem]:
        """``items`` and every file linked to them (extras, samples, sidecars), in whatever folder."""
        wanted = {i.id for i in items}
        files = [i for i in self.items if not i.is_dir]
        owners = self.link_owners(files)
        out = {i.id: i for i in items}
        changed = True
        while changed:
            changed = False
            for i in files:
                owner = owners.get(i.id)
                if owner is not None and owner.id in wanted and i.id not in wanted:
                    wanted.add(i.id)
                    out[i.id] = i
                    changed = True
        return list(out.values())

    def _folder_base(self, item: MediaItem, drops: list[Path]) -> Path:
        """The root of the list for ``item``: its shortcut, the dropped folder it is in, or the folder
        of a dropped file. The root itself is never a row: folder rows start below it."""
        parent = item.source.parent
        if item.origin:
            base = Path(item.origin)
            return base if base in item.source.parents else parent
        for path in drops:
            if path == item.source:
                return parent
            if path in item.source.parents:
                return path
        return parent

    def nest_in_folders(self, rows: list[RowNode], items: list[MediaItem] | None = None,
                        extra_drops: Iterable[Path] = ()) -> list[RowNode]:
        """Put top-level ``rows`` under folder rows, one per real directory between the base of the
        list (shortcut / dropped folder) and the file. Pure path arithmetic: no disk access."""
        items = self.items if items is None else items
        drops = [*self.input_paths, *(Path(p) for p in extra_drops)]
        dir_targets = {i.source: i for i in items if i.is_dir and _changes(i)}
        folders: dict[Path, RowNode] = {}
        out: list[RowNode] = []

        def folder_row(path: Path, base: Path, first: MediaItem) -> RowNode:
            node = folders.get(path)
            if node is not None:
                return node
            stand_in = MediaItem(source=path, id=f"{GROUP_PREFIX}folder:{path}", is_dir=True,
                                 status=ItemStatus.UNCHANGED, origin=first.origin)
            real = dir_targets.get(path)
            if real is not None:
                stand_in.target_path = real.target_path
            node = folders[path] = RowNode(stand_in, [], GroupInfo())
            if path.parent == base or base not in path.parents:
                out.append(node)
            else:
                folder_row(path.parent, base, first).children.append(node)
            return node

        for row in rows:
            item = row.item
            base = self._folder_base(item, drops)
            parent = item.source.parent
            if parent == base or base not in parent.parents:
                out.append(row)
            else:
                folder_row(parent, base, item).children.append(row)

        def finish(node: RowNode) -> tuple[int, int | None]:
            """(file rows, most recent ``added``) of the row and below."""
            if node.group is None:
                count, newest = 1, valid_added(node.item.added)  # a garbage date never becomes a folder's date
            else:
                node.children.sort(key=lambda n: (n.group is None, n.item.source.name.casefold()))
                count, newest = 0, None
            for child in node.children:
                n, a = finish(child)
                count += n
                if a is not None and (newest is None or a > newest):
                    newest = a
            if node.group is not None:
                node.group.files, node.group.added = count, newest
            return count, newest

        for node in out:
            finish(node)
        out.sort(key=lambda n: (n.group is None, n.item.source.name.casefold()))
        return out

    def folder_rows(self) -> list[FolderRow]:
        """Folders that change, then virtual rows for the folders the plan will create."""
        rows = [FolderRow(i.source, i.target_path, i, False, i.origin) for i in self.items
                if i.is_dir and _changes(i)]
        plan = self.plan or OperationPlan(self.mode)  # never rebuilt here: the worker refreshes the plan
        by_id = {i.id: i for i in self.items}
        origin_of: dict[Path, str | None] = {}  # source of the first operation that needs the folder
        for op in plan.operations:
            item = by_id.get(op.item_id or "")
            for d in op.dirs_to_create:
                origin_of.setdefault(d, item.origin if item is not None else None)
        rows.extend(FolderRow(d, d, None, True, origin_of.get(d)) for d in plan.dirs_to_create)
        return rows
