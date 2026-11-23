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
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core.analysis import AnalysisContext, is_generic_folder, analyze_items, make_context, refresh_item_proposal
from cleanname.core import volumes
from cleanname.core.config import NamingSettings, Settings, save_settings
from cleanname.core.executor import ExecutionReport, execute
from cleanname.core.cleanup import (
    CleanupCandidate,
    CleanupReport,
    empty_quarantine,
    execute_cleanup,
    run_auto_cleanup,
)
from cleanname.core.cleanup import detect as cleanup_detect
from cleanname.core.history import KIND_APPLY, KIND_CLEANUP, KIND_UNDO, BatchSummary, HistoryStore
from cleanname.core.inplace import IGNORE, analyze_plex, is_valid_override, split_override
from cleanname.core.analysis_cache import (
    ROOT_REL, AnalysisCache, CacheDiff, CacheRow, compute_diff, config_fingerprint, item_from_data, item_to_data)
from cleanname.core.library_index import LibraryIndex
from cleanname.core.user_edits import SavedEdit, UserEditsStore
from cleanname.core.models import (
    ExtraCategory,
    FileRole,
    ItemStatus,
    MediaItem,
    MediaType,
    Mode,
    Operation,
    OperationPlan,
    OpState,
)
from cleanname.core.normalize import sanitize_component
from cleanname.core.plex import build_sidecar_target
from cleanname.core.planner import build_plan, protected_dirs_for
from cleanname.core.structural import (
    StructuralAction,
    StructuralChange,
    actions_by_origin,
    structural_by_origin,
)
from cleanname.core.rename_rules import Rule
from cleanname.core.shortcut_state import ShortcutRecord, now_iso
from cleanname.core.progressive import PROGRESSIVE_MIN_ITEMS, pending_items, plan_chunks
from cleanname.core.scanner import ScanResult, is_filtered_name, scan

log = logging.getLogger(__name__)

MSG_CHANGED = "Changed on disk since last scan — verify this shortcut"
MSG_MISSING = "Missing on disk — verify this shortcut"
MSG_OFFLINE = "Volume offline"

_TOGGLEABLE = (ItemStatus.READY, ItemStatus.REVIEW)
_SIDECAR_ROLES = (FileRole.SUBTITLE, FileRole.METADATA, FileRole.IMAGE)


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

    #: items (files; folders for an explicit choice) the user unchecked: they are not applied
    unchecked: set[str] = field(default_factory=set)
    #: folders the user explicitly checked (a folder otherwise follows the files it contains)
    checked_dirs: set[str] = field(default_factory=set)
    #: bumped on every change of the selection (cache key of the Apply counter)
    version: int = 0

    def clear(self) -> None:
        self.unchecked.clear()
        self.checked_dirs.clear()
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


class Session:
    """Items being worked on, with manual overrides that survive re-analysis."""

    def __init__(self, settings: Settings, mode: Mode = Mode.PLEX,
                 rename_rules: list[Rule] | None = None, *, settings_file: Path | None = None,
                 library_index: LibraryIndex | None = None) -> None:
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
        self.mode = mode
        self.rename_rules: list[Rule] = list(rename_rules or [])
        self.items: list[MediaItem] = []
        self.input_paths: list[Path] = []
        self.inclusion_overrides: dict[str, bool] = {}
        self._previous_status: dict[str, ItemStatus] = {}
        self._ctx: AnalysisContext | None = None
        #: folder listings used by the in-place analysis, per (folder, excluded folder); dropped
        #: whenever the disk or the item list may have changed
        self._siblings: dict[tuple[Path, Path | None], list[str]] = {}
        self.bookmark_moves: list[tuple[str, str]] = []  # (old, new) of renamed/moved bookmarks, until taken
        #: shortcuts whose full content was loaded by a verification
        self.loaded_origins: set[str] = set()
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
        #: is a shortcut folder reachable? The window plugs the volume monitor's cached answer in; the
        #: default asks the disk (a stale empty mountpoint of an unmounted NAS counts as unreachable)
        self.is_origin_available: Callable[[str], bool] = lambda origin: volumes.is_available(origin)
        #: markers written on rows by an Apply (changed on disk, offline, failed), by source path;
        #: re-applied after every analysis, dropped when the shortcut is verified again
        self.apply_alerts: dict[str, tuple[ItemStatus, str]] = {}

    def offline_origins(self, origins: Iterable[str | None]) -> set[str]:
        """The shortcuts among ``origins`` that are not reachable (one availability call each)."""
        return {o for o in {o for o in origins if o} if not self.is_origin_available(o)}

    @property
    def library_index(self) -> LibraryIndex:
        """Index of the shortcut trees (default location, created lazily; no I/O until used)."""
        if self._library_index is None:
            self._library_index = LibraryIndex()
        return self._library_index

    @property
    def analysis_cache(self) -> AnalysisCache:
        if self._cache is None:
            self._cache = AnalysisCache()
        return self._cache

    def cache_fingerprint(self) -> str:
        return config_fingerprint(self.settings)

    def has_cache(self, origin: str) -> bool:
        try:
            return self.analysis_cache.has(origin, self.cache_fingerprint())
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

    def load_cached(self, origins: Iterable[str]) -> list[str]:
        """List the cached content of shortcuts without parsing anything; returns those loaded."""
        loaded: list[str] = []
        fingerprint = self.cache_fingerprint()
        for origin in origins:
            base = Path(origin)
            if origin in self.loaded_origins:
                continue
            try:
                rows = self.analysis_cache.load(origin, fingerprint)
            except (sqlite3.Error, OSError, ValueError) as exc:
                log.warning("Analysis cache: could not read %s: %s", origin, exc)
                continue
            if rows is None:
                continue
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
            loaded.append(origin)
        return loaded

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
            if saved and saved.unchecked:
                edits.unchecked.add(item.id)
            if saved and saved.checked_dir:
                edits.checked_dirs.add(item.id)
        edits.version += 1
        done: set[str] = set()
        for item in dirty:
            key = item.group_id or item.id
            if key not in done:
                done.add(key)
                self._reanalyze_group(item)
        if dirty:
            self._apply_ignores(self.items)

    def cache_diff(self, origin: str, index: LibraryIndex) -> CacheDiff | None:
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
                          existing={i.source for i in self.items})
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
        if batch and not analyze_plex(batch, self.settings, self._context().parser, reuse_release=True,
                                      siblings_cache=self._siblings, cancel=cancel):
            return False
        self._apply_manual_names(batch)
        self._apply_ignores(batch)
        return True

    @property
    def edits_store(self) -> UserEditsStore:
        """Persistent user edits (names, content types, unchecked, Ignore), saved automatically."""
        if self._edits_store is None:
            self._edits_store = UserEditsStore()
        return self._edits_store

    def _remember(self, items: Iterable[MediaItem]) -> None:
        """Save the user's choices on ``items`` (autosave, debounced; nothing is applied)."""
        edits = self.user_edits
        for item in items:
            self.edits_store.update(item.source, SavedEdit(
                name=item.user_name, content=item.content_override,
                unchecked=item.id in edits.unchecked, checked_dir=item.id in edits.checked_dirs))

    def _load_edits(self, items: Iterable[MediaItem]) -> None:
        """Give new items the choices saved for their path."""
        edits = self.user_edits
        for item in items:
            saved = self.edits_store.get(item.source)
            if saved is None:
                continue
            item.user_name = saved.name
            item.content_override = saved.content
            if saved.unchecked:
                edits.unchecked.add(item.id)
            if saved.checked_dir:
                edits.checked_dirs.add(item.id)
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
        scope = list(groups.values())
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

    def _index_call(self, what: str, call: Callable[[LibraryIndex], None]) -> None:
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
                    existing={i.source for i in self.items}, cancel=cancel, progress=progress,
                    allow_exceed_limit=allow_exceed_limit)

    def invalidate_caches(self) -> None:
        """Forget the cached folder listings (the disk or the item list changed)."""
        self._siblings.clear()
        self.structural_by_origin = None
        self.actions_by_origin = None

    def add_items(self, items: list[MediaItem], paths: Iterable[Path], *, apply_edits: bool = True) -> None:
        self.invalidate_caches()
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
        """Analyse every item; keep user names and inclusion overrides. False if cancelled."""
        self._ctx = None
        self.invalidate_caches()
        self._previous_status.clear()
        self._conflicts.clear()
        if self.mode is Mode.PLEX:
            if not analyze_plex(self.items, self.settings, self._context().parser,
                                cancel=cancel, progress=progress, on_item=on_item):
                return False
            self._apply_manual_names(self.items)
            self._apply_ignores(self.items)
            return True
        if not analyze_items(self.items, self._context(), cancel=cancel, progress=progress,
                             on_item=on_item):
            return False
        self._reapply_overrides(self.items)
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
        self.invalidate_caches()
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
            self.user_edits.unchecked.discard(item_id)
            self.user_edits.checked_dirs.discard(item_id)
            self.pending_check.discard(item_id)
        if self.mode is Mode.PLEX:  # folders of groups that left the list have nothing to do any more
            live = {i.group_id for i in self.items if not i.is_dir}
            self.items = [i for i in self.items if not (i.is_dir and i.group_id and i.group_id not in live)]
        for item in self.items:
            item.linked_ids = [s for s in item.linked_ids if s not in doomed]
            if item.parent_id in doomed:
                item.parent_id = None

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
        self.inclusion_overrides.clear()
        self._previous_status.clear()
        self.loaded_origins.clear()
        self.pending_by_origin = {}
        self.user_edits.clear()
        self.pending_check.clear()

    def remove_origin(self, origin: str) -> None:
        """Drop every item that came from the shortcut ``origin`` (disk untouched)."""
        self.loaded_origins.discard(origin)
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
                   dependents: Mapping[str, list[MediaItem]] | None = None) -> bool:
        """Is ``item`` selected for Apply? (checked by default; a folder follows its files unless chosen)."""
        by_id = by_id if by_id is not None else self.item_map()
        owner = self.check_owner(item, by_id)
        edits = self.user_edits
        if not owner.is_dir:
            return owner.id not in edits.unchecked
        if owner.id in edits.checked_dirs:
            return True
        if owner.id in edits.unchecked:
            return False
        below = (dependents if dependents is not None else self.dependents_by_folder(by_id)).get(owner.id, [])
        return not below or any(d.id not in edits.unchecked for d in below)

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
                edits.unchecked.discard(owner.id)
                if owner.is_dir:
                    edits.checked_dirs.add(owner.id)
            else:
                edits.unchecked.add(owner.id)
                edits.checked_dirs.discard(owner.id)
            touched.append(owner)
        edits.version += 1
        self._remember(touched)

    def check_all(self, value: bool, origin_ok: Callable[[MediaItem], bool] | None = None) -> None:
        """Check (back to the default) or uncheck every item of a source."""
        scope = [i for i in self.items if origin_ok is None or origin_ok(i)]
        if value:
            for item in scope:
                self.user_edits.unchecked.discard(item.id)
                self.user_edits.checked_dirs.discard(item.id)
            self.user_edits.version += 1
            self._remember(scope)
        else:
            self.set_checked(scope, False)

    def accepted_ids(self, origin_ok: Callable[[MediaItem], bool] | None = None) -> set[str]:
        """Ids Apply would run: checked items of the source, their sidecars, the folders they need.

        A folder runs when the user checked it, or (not unchecked) when a checked file below it does.
        """
        by_id = self.item_map()
        dependents = self.dependents_by_folder(by_id)
        accepted: set[str] = set()
        for item in self.items:
            if (origin_ok is not None and not origin_ok(item)) or self.follows_parent(item, by_id):
                continue
            if not self.is_checkable(item, by_id) or not self.is_checked(item, by_id, dependents=dependents):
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
            "unchecked": path(self.user_edits.unchecked),
            "checked_dirs": path(self.user_edits.checked_dirs),
        }

    # -- plan --------------------------------------------------------------------------------
    def build_plan(self, item_filter: Callable[[MediaItem], bool] | None = None, *,
                   cancel: Callable[[], bool] | None = None,
                   listing: dict[Path, dict[str, str]] | None = None) -> OperationPlan:
        """Plan of the items accepted by ``item_filter`` (default: all of them).

        A filtered plan only holds the operations, sidecars and folder operations of those items.
        ``cancel`` (polled between operations) aborts the pass with :class:`PlanCancelled`.
        """
        items = list(self.items) if item_filter is None else [i for i in self.items if item_filter(i)]
        plan = build_plan(items, self.mode, self.settings, cancel=cancel, listing=listing)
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
        for raw in paths:
            path = Path(raw).expanduser().absolute()
            known = {i.source for i in self.items} | {i.source for i in total.items}
            origin = (origins or {}).get(path)
            result = scan([path], self.settings, Mode.PLEX, existing=known, cancel=cancel,
                          progress=progress, allow_exceed_limit=allow_exceed_limit, on_path=on_path,
                          on_batch=(None if on_batch is None
                                    else lambda items, o=origin: on_batch(o, items)))
            if result.limit_exceeded and not allow_exceed_limit:
                total.limit_exceeded = True  # nothing is added: the caller asks, then retries
                continue
            for item in result.items:
                item.scope_root = path.parent
                item.origin = origin
            total.items.extend(result.items)
            total.skipped.extend(result.skipped)
            total.duplicates.extend(result.duplicates)
            total.warnings.extend(result.warnings)
            total.limit_exceeded = total.limit_exceeded or result.limit_exceeded
            if result.items:
                self.add_items(result.items, [] if origin else [path])
        return total

    def _container_dirs(self) -> set[Path]:
        roots = self.settings.roots
        return {Path(r).expanduser().absolute()
                for r in (roots.movies, roots.tv, roots.downloads, roots.staging) if r}

    def verify(self, bookmarks: Iterable[str | Path] | None = None, *,
               cancel: threading.Event | None = None,
               on_path: Callable[[Path, bool], None] | None = None,
               on_item: Callable[[MediaItem], None] | None = None,
               progress: Callable[[int, int], None] | None = None,
               on_partial: Callable[[str, list[RowNode], bool], None] | None = None) -> VerifyResult:
        """Scan the bookmarks (folder included) and add every media group found, compliant ones too.

        ``on_partial(origin, rows, flush)`` streams a shortcut not loaded yet (see
        :meth:`stream_analysis`): rows of "Analyzing…" files while scanning, then the analysed rows
        of each chunk; ``flush`` marks the end of the chunks. The final analysis below is unchanged
        and alone decides the session state.

        The items get the bookmark as ``origin`` (an item already listed as a drop takes it). The
        result still counts the groups to rename and the compliant ones. A bookmark folder is itself
        analysed (scope = its parent) so it can be renamed when it is a release folder; a container
        (library root, generic folder) is only scanned for its contents.
        """
        out = VerifyResult()
        self.invalidate_caches()
        parser = self._context().parser
        reals: dict[Path, str] = {}
        known = {_real_of(i.source, reals): i for i in self.items}
        listing: dict[Path, dict[str, str]] = {}
        containers = self._container_dirs()
        was_empty = not self.items
        analysed: list[list[MediaItem]] = []  # the item list of each folder analysed in this call

        current_files = 0
        purged = False  # apply markers dropped: the rows are re-analysed below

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
            purged = self._drop_alerts([folder]) or purged
            if str(folder) in self.loaded_origins:  # refresh: what left the disk leaves the list
                self.remove([i.id for i in self.items
                             if i.origin == str(folder) and not os.path.lexists(i.source)])
                known = {_real_of(i.source, reals): i for i in self.items}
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
                                            progress=progress, on_partial=on_partial,  # type: ignore[arg-type]
                                            siblings_cache=warm):
                    break
            if not analyze_plex(result.items, self.settings, parser, cancel=cancel,
                                progress=progress, on_item=on_item, siblings_cache=warm):
                break
            analysed.append(result.items)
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
                    existing = known.get(real)
                    if existing is None:
                        m.origin = origin
                        known[real] = m
                        out.added.append(m)
                        fresh = True
                    elif existing.origin is None:  # dropped earlier: it now belongs to the shortcut
                        existing.origin = origin
                        fresh = True
                if fresh and needs_rename:
                    out.to_rename[origin] = out.to_rename.get(origin, 0) + 1
            for m in result.items:  # ignored items stay listed (greyed), whatever their group
                real = result.reals.get(m.source) or _real_of(m.source, reals)
                if m.ignored and real not in known:
                    m.origin = origin
                    known[real] = m
                    out.added.append(m)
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
            only = analysed[0] if len(analysed) == 1 else None
            # a single folder analysed into an empty session whose list is exactly what was analysed
            # (same objects, same order): a second pass over everything would give the same result
            covered = (was_empty and only is not None and len(only) == len(self.items)
                       and all(a is b for a, b in zip(only, self.items, strict=True)))
            if self.mode is Mode.PLEX and not covered:
                self.analyze()
                purged = False
        if purged and self.mode is Mode.PLEX:
            self.analyze()
        self._scan_listing = listing or None
        if self.mode is Mode.PLEX and out.records:
            self.save_analysis_cache([o for o, r in out.records.items() if not r.missing])
        return out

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
        before = {i.id: self._fingerprint(i) for g in groups for i in g}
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
        return [i for g in groups for i in g if self._fingerprint(i) != before[i.id]]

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
        """Re-run the in-place analysis on one group; names are not parsed again, only the override changed."""
        if group is None:
            group = self._group_of(item)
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
                     use_scan_listing: bool = False) -> OperationPlan:
        """Rebuild the plan (read-only), flag conflicting items and cache ``pending_count``.

        ``cancel`` is polled between operations: :class:`PlanCancelled` is raised and the previous
        plan stays in place (the caller has a newer request to run).
        ``use_scan_listing`` answers the existence checks from the folders the last verify just listed
        (no disk call); any later plan check goes back to the disk.
        """
        with self._plan_lock:
            listing, self._scan_listing = (self._scan_listing if use_scan_listing else None), None
            return self._refresh_plan_locked(cancel, listing)

    def _refresh_plan_locked(self, cancel: Callable[[], bool] | None,
                             listing: dict[Path, dict[str, str]] | None = None) -> OperationPlan:
        started = time.perf_counter()
        saved = dict(self._conflicts)
        self._clear_conflicts()  # the old conflict messages must not leak into the new operations
        try:
            plan = self.build_plan(cancel=cancel, **({"listing": listing} if listing else {}))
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
        for op in plan.operations:
            item = by_id.get(op.item_id or "")
            if item is None or not op.selected or not op.is_blocked or item.id in self._conflicts:
                continue
            message = "; ".join([*op.errors, *(c.message for c in op.conflicts if c.blocking)])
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
        item_filter: Callable[[MediaItem], bool] | None = None,
    ) -> ExecutionReport:
        """Execute the plan (conflicts are skipped and reported), then update the session.

        ``item_filter`` restricts the run to the items it accepts (e.g. one source): the plan is
        rebuilt from those items only, so nothing of the others (sidecars, folder operations) runs.
        """
        plan = self.refresh_plan()
        if item_filter is not None:
            plan = self.build_plan(item_filter)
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
            plan = self.build_plan(lambda i: i.id not in out and (item_filter is None or item_filter(i)))
        self.invalidate_caches()
        report = execute(plan, self.settings, history=history, progress=progress, cancel=cancel)
        report.preflight_skipped = skipped
        self.apply_report(report)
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
            try:
                known[origin] = self.library_index.entries(origin)
            except (sqlite3.Error, OSError):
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

    def undo_last(self, history: HistoryStore) -> ExecutionReport | None:
        """Undo the most recent apply batch that is not undone yet; None when there is none."""
        batch = self.last_apply_batch(history)
        if batch is None:
            return None
        return self.undo_batch(history, batch.id)

    def undo_batch(self, history: HistoryStore, batch_id: str) -> ExecutionReport:
        """Undo one given apply batch (blocked operations are skipped and reported)."""
        plan = history.build_undo_plan(batch_id, self.settings)
        self.invalidate_caches()
        report = execute(plan, self.settings, history=history, kind=KIND_UNDO, undo_of=batch_id)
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

    def _prune_items(self, gone: set[Path]) -> None:
        offline = self.offline_origins(i.origin for i in self.items)  # never judge an unreachable volume
        flagged = {k for k, (_s, m) in self.apply_alerts.items() if m == MSG_MISSING}  # row stays, with its alert
        self.items = [i for i in self.items if i.source not in gone
                      and (i.origin in offline or str(i.source) in flagged or os.path.lexists(i.source))]
        ids = {i.id for i in self.items}
        for item in self.items:
            item.linked_ids = [s for s in item.linked_ids if s in ids]
            if item.parent_id not in ids:
                item.parent_id = None

    def empty_quarantine(self, root: str | Path, history: HistoryStore | None = None):
        """PERMANENT deletion of a root's quarantine; returns (listing, execution report)."""
        return empty_quarantine(root, self.settings, history or HistoryStore())

    def apply_report(self, report: ExecutionReport) -> None:
        """Move the sources of the done operations to their new paths, then re-analyse (idempotent)."""
        if report.batch_id in self._reported:
            return
        self._reported.add(report.batch_id)
        self.invalidate_caches()
        done = [(r.source, r.target) for r in report.results if r.state is OpState.DONE]
        if report.kind == KIND_APPLY:  # failures stay visible on their rows
            listed = {str(i.source) for i in self.items}
            for r in report.results:
                key = str(r.source)
                if r.state is OpState.DONE:
                    self.apply_alerts.pop(key, None)
                elif r.state is OpState.FAILED and key in listed:
                    self.apply_alerts[key] = (ItemStatus.FAILED, r.message or "Failed")
        self._remap_many(done)
        self.edits_store.remap(done)
        if done and self.settings.bookmarks:
            self._index_call("remap", lambda idx: idx.remap_many(done))
        self._remap_bookmarks(report)
        self._prune_items(set(report.removed_dirs))
        self._conflicts.clear()
        self.analyze()
        self.refresh_plan()
        if done and self.mode is Mode.PLEX:
            touched = {o for o in self.loaded_origins
                       if any(str(p).startswith(o + os.sep) for pair in done for p in pair)}
            self.save_analysis_cache(touched)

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

    def _remap_many(self, moves: list[tuple[Path, Path]]) -> None:
        """Follow renames in order, as if each ``(source, target)`` were applied to every item in turn.

        Linear: the moves are indexed by source; an item looks its own path and its ancestors up and
        takes the earliest move (after the last one it took) that applies, until none is left.
        """
        by_source = _index_moves(moves)
        if by_source:
            for item in self.items:
                item.source = _follow_moves(item.source, by_source)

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

        def finish(node: RowNode) -> int:
            if node.group is None:
                return 1 + sum(finish(c) for c in node.children)
            node.children.sort(key=lambda n: (n.group is None, n.item.source.name.casefold()))
            node.group.files = sum(finish(c) for c in node.children)
            return node.group.files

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
