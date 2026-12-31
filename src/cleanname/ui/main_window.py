"""Main window of CleanName: shortcuts panel, files/folders views, toolbar, details and status bar.

The window only presents the Session and forwards user intents to it; every disk write goes
through ``Session.apply`` / ``Session.undo_last`` (the executor), run in a worker thread.
"""

from __future__ import annotations

import atexit
import contextlib
import copy
import dataclasses
import functools
import html
import logging
import os
import sys
import threading
import re
import time
import unicodedata
import weakref
from collections import Counter
from pathlib import Path

from PySide6.QtCore import (
    QByteArray,
    QDateTime,
    QItemSelection,
    QItemSelectionModel,
    QLocale,
    QMimeData,
    QModelIndex,
    QPoint,
    QProcess,
    Qt,
    QThread,
    QTimer,
    Signal,
    qVersion,
    Slot,
)
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDockWidget,
    QFileDialog,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cleanname import __version__
from cleanname.core import naming_format, volume_state, volumes
from cleanname.core.cleanup import CleanupReport
from cleanname.core.config import (
    Settings,
    load_settings,
    save_settings,
    tmdb_token,
)
from cleanname.core.executor import ExecutionReport
from cleanname.core.history import HistoryStore
from cleanname.core.library_index import IndexResult
from cleanname.core.models import ItemStatus, MediaItem, MediaType, OpState
from cleanname.core.scanner import ScanResult
from cleanname.core.session import RowNode, Session, VerifyResult, count_files, current_paths, is_pending_batch
from cleanname.ui.finder import reveal_in_finder
from cleanname.ui.gc_guard import install_gui_thread_gc
from cleanname.core.shortcut_state import (
    ShortcutRecord,
    load_shortcut_state,
    save_shortcut_state,
    shortcut_state_path,
    tooltip_text,
)
from cleanname.core.startup_findings import StartupFindings, collect_findings
from cleanname.diagnostics import UiWatchdog, install_crash_logging, install_excepthook
from cleanname.logging_setup import error_log_path, log_session_start, setup_logging
from cleanname.ui.cleanup_dialog import CleanupDialog
from cleanname.ui.delegates import ContentTypeDelegate, RowDelegate
from cleanname.ui.header import HeaderBar
from cleanname.core.parsing import memo as parse_memo
from cleanname.ui.app_icon import load_app_icon
from cleanname.ui.details_panel import DetailsPanel
from cleanname.ui.history_dialog import HistoryDialog
from cleanname.ui.new_items_dialog import NewItemsDialog
from cleanname.core.structural import ALL_SHORTCUTS, NOT_STRUCTURAL, ActionCategory, actions_by_origin
from cleanname.core.problems import ERROR_STATUSES, REFRESH, RENAME, repair_of
from cleanname.core.watch import SUPPORTED_TYPES
from cleanname.ui.startup_banner import StartupBanner, banner_text
from cleanname.ui.actions_view import ActionsView
from cleanname.ui.structural_banner import ErrorsBanner, PendingActionsBanner
from cleanname.ui.naming_dialog import NamingDialog
from cleanname.ui.preferences_dialog import PreferencesDialog
from cleanname.ui.quarantine_dialog import EmptyQuarantineDialog
from cleanname.ui.watch_dialog import WatchDialog, WatchService
from cleanname.ui.shortcuts_panel import SOURCE_ALL, SOURCE_DROPS, SOURCE_SHORTCUT, ShortcutsPanel, Source
from cleanname.ui.table_model import (
    COL_ADDED,
    COL_CONFIDENCE,
    COL_CONTENT,
    COL_ORIGINAL,
    COL_STATUS,
    COL_TRANSFORMED,
    COL_WARNINGS,
    DEFAULT_VISIBLE_COLUMNS,
    FILE_COLUMNS,
    HEADERS,
    STATUS_FILTERS,
    TYPE_FILTERS,
    FileTreeModel,
    FolderFilterProxy,
    FolderTableModel,
    ItemFilterProxy,
    ResetCoalescer,
    origin_matches,
    target_path_of,
)
from cleanname.ui import folder_picker
from cleanname.ui.ui_state import load_ui_state, save_ui_state, ui_state_path
from cleanname.ui.update_ui import Updater
from cleanname.ui.sizes_view import SizesView
from cleanname.ui.widgets import CentralArea, ControlButton, DropZone, FooterBar, ItemTreeView, LoadBar, NoticePane
from cleanname.ui import style
from cleanname.ui.workers import EDIT_FIX, PHASE_VERIFY, AnalysisWorker, abandon_if_running, EditResult, IndexWorker, ScanActivity, VolumeMonitor, WorkerThread

log = logging.getLogger(__name__)


def _descendants(node):
    """Real (non-group) rows below a tree node, depth first."""
    for child in node.children:
        if child.group is None:
            yield child
        yield from _descendants(child)

PARTIAL_APPLY_MS = 300  # streamed rows are applied to the list at most this often
VIEW_FILES = "files"
VIEW_FOLDERS = "folders"
VIEW_SIZES = "sizes"
VIEW_ACTIONS = "actions"
VIEWS = [VIEW_FILES, VIEW_FOLDERS, VIEW_SIZES, VIEW_ACTIONS]
_VIEW_LABELS = {VIEW_FILES: "Files", VIEW_FOLDERS: "Folders", VIEW_SIZES: "Sizes", VIEW_ACTIONS: "Actions"}
_PAGE_VIEWS = (VIEW_SIZES, VIEW_ACTIONS)  # full pages: no list filters, no load / offline / pending bars
_LIST_VIEWS = (VIEW_FILES, VIEW_FOLDERS)  # the views that are item lists (the others have no rows)
_DEFAULT_WIDTHS = {COL_CONTENT: 150, COL_STATUS: 120, COL_CONFIDENCE: 90, COL_WARNINGS: 80, COL_ADDED: 130}
_STRETCHED = (COL_ORIGINAL, COL_TRANSFORMED)
_SIDEBAR_WIDTH = 300
#: footer counters: (key of ItemModel.counts, label, Status filter)
_COUNTERS = (("ready", "ready", "ready"), ("review", "need review", "review"), ("error", "errors", "problems"),
             ("unchanged", "unchanged", "unchanged"), ("excluded", "excluded", "excluded"))
SIZES_DISABLED_TIP = "Select a shortcut to see sizes"
_OPTIONAL_COLUMNS = [COL_CONTENT, COL_STATUS, COL_CONFIDENCE, COL_WARNINGS, COL_ADDED]
#: the columns that existed before ``columns_known`` was saved
_HISTORICAL_COLUMNS = [COL_ORIGINAL, COL_TRANSFORMED, COL_CONTENT, COL_STATUS, COL_CONFIDENCE, COL_WARNINGS]
_DEFAULT_SORT = (COL_ADDED, "desc")  # files view: newest first
# settings that change neither a name nor the analysis of listed items (launch, Apply, cleanup, next scan)
_NO_REANALYSIS = frozenset({
    "verify_shortcuts_on_startup", "check_for_updates", "default_mode", "watch", "execution", "cleanup", "scan.max_depth",
    "scan.max_items", "scan.follow_symlinks", "scan.include_hidden", "scan.exclude_patterns",
})


def _analysis_view(settings: Settings) -> dict:
    """``settings`` without :data:`_NO_REANALYSIS`."""
    data = dataclasses.asdict(settings)
    for path in _NO_REANALYSIS:
        section, _, name = path.rpartition(".")
        del (data[section] if section else data)[name]
    return data


def _problem_groups(report: ExecutionReport) -> dict[tuple[Path, str], str]:
    """(source, cause) -> state of every operation that did not run; the cause carries no path."""
    rows = [(Path(src), "skipped", msg) for src, msg in report.preflight_skipped.items()]
    rows += [(r.source, r.state.value, r.message) for r in report.results
             if r.state in (OpState.FAILED, OpState.SKIPPED)]
    out = {}
    for source, state, message in rows:
        cause = re.sub(r"^\w+Error: (\[Errno \d+\] )?", "", message)
        out[source, re.split(r":| \(| '?/", cause)[0] or state] = state
    return out


def _problem_summary(groups: dict[tuple[Path, str], str]) -> list[str]:
    """One line per state and cause: « 3 skipped: target already exists (a, b, +1 more) »."""
    names: dict[tuple[str, str], list[str]] = {}
    for (source, cause), state in groups.items():
        names.setdefault((state, cause), []).append(source.name)
    return [f"{len(n)} {state}: {cause} ({', '.join(n[:3])}{f', +{len(n) - 3} more' if len(n) > 3 else ''})"
            for (state, cause), n in names.items()]


def paths_from_mime(mime: QMimeData) -> list[Path]:
    """Local file paths carried by a drop (Finder URLs)."""
    if not mime.hasUrls():
        return []
    return [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile() and url.toLocalFile()]


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


MAGIC_TEXT = (
    "CleanName will rename and organise the content of {names} automatically, without asking you.\n\n"
    "• This includes the files already in it, and every film or series added later, once complete.\n"
    "{grouping}"
    "• Unclear files are left untouched: they wait in ⚙ > Watched Folders….\n"
    "• It works while CleanName is open. Every change can be undone from that same window."
)


MAGIC_GROUPING = "• Films of the same saga go together into one “… Collection” folder.\n"


def _watched_path(folder: object) -> str:
    """Path of a watched folder of the settings, written like a shortcut."""
    path = folder.get("path") if isinstance(folder, dict) else None
    return str(Path(path)) if path and isinstance(path, str) else ""


def shortcut_tooltip(path: str, record: ShortcutRecord | None) -> str:
    """Path, then ``Last refreshed <local date> — N to rename · M compliant`` once refreshed."""
    if record is None:
        return path
    when = record.verified_at()
    text = QLocale().toString(QDateTime(when), QLocale.FormatType.ShortFormat) if when else "?"
    return f"{path}\n{tooltip_text(record, text)}"


NOTHING_NEW_TEXT = "Shortcuts checked: nothing new"


class MainWindow(QMainWindow):
    """Top-level window. It only presents the Session and forwards user intents to it."""

    reindex_finished = Signal(object)  # list[IndexResult]: every requested shortcut was walked

    #: quiet time after the last content-type change before the full plan is rebuilt (ms)
    PLAN_DEBOUNCE_MS = 800  # a burst of edits
    PLAN_FAST_DEBOUNCE_MS = 150  # a drop (and Apply, later): nothing else is about to change

    def __init__(self, settings: Settings, *, state_path: Path | None = None,
                 history: HistoryStore | None = None, settings_file: Path | None = None,
                 shortcut_state_file: Path | None = None) -> None:
        super().__init__()
        self.settings = settings
        self._state_path = state_path or ui_state_path()
        self._state = load_ui_state(self._state_path)
        self.session = Session(settings, settings_file=settings_file)
        self.history = history or HistoryStore()
        self.watch = WatchService(self.history, self)  # idle until start_watching()
        self._watch_dialog: WatchDialog | None = None
        self._moved_in: set[str] = set()  # shortcuts whose content the watcher changed: to refresh
        self._moved_timer = QTimer(self, singleShot=True, interval=3000)  # one refresh per burst
        self._moved_timer.timeout.connect(self._refresh_moved)
        self.watch.moved.connect(self._on_watcher_moved)
        self._busy = False
        # checks toggled while a task runs: shown through the overlay (source path -> value), given to the
        # session in order when the task ends (the worker owns the session until then)
        self._check_overlay: dict[Path, bool] = {}
        self._check_queue: list[tuple] = []
        self._after_prune: list[Path] | None = None  # cleanup roots waiting for the worker's prune
        self._collapsed_groups: set[str] = set()  # folder rows closed by the user
        self._plan_gen = 0  # generation of the last change that makes the plan obsolete
        self._naming_dialog: NamingDialog | None = None
        self._plan_dirty: set[str | None] = set()  # origins changed since the last completed plan check
        self._plan_dirty_all = False  # ... or everything (naming format, settings, unknown scope)
        self._plan_fast = False  # a trigger wants the short debounce
        self._drop_skipped_text = ""  # why a drop added nothing (status bar at the end of the task)
        self._plan_stale = False  # the plan is being (re)checked in the background: Apply says Checking…
        self._count_cache: tuple | None = None
        self._accepted_cache: tuple | None = None
        self._tooltip_cache: tuple | None = None  # (plan, count key, results) behind the Apply label and tooltip
        self._notice_action = self._clear_filters  # what the button of the notice does
        self._applied_search = ""  # search text the lists are filtered with (lags behind the field)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._apply_search)
        self._dropped_cache: tuple[tuple[Path, ...], list[Path]] | None = None
        self._folders_dirty = False  # the folders list is out of date (rebuilt when it is shown)
        self._keep_selection: tuple[list[str], str | None] | None = None
        self._executing = False  # Apply or Undo running: the window cannot be closed
        self._allow_exceed = False
        self._current_paths: list[Path] = []
        self._rescan_paths: list[Path] | None = None
        self._pending_message = ""
        self._pending_report: tuple[str, ExecutionReport | None] | None = None
        self._verify_targets: list[str] = []
        self._shortcut_state_file = shortcut_state_file or shortcut_state_path()
        self.shortcut_state = load_shortcut_state(self._shortcut_state_file)
        self._startup_check = False  # the launch check (index walk) is running
        self._findings: StartupFindings | None = None  # what the banner announces
        self._review_pending = False  # Review & Rename was clicked: report once the analysis ends
        #: source filter last applied to each proxy (the hidden list is filtered when it is shown)
        self._proxy_source: dict[str, Source | tuple[None, None]] = {"files": (None, None), "folders": (None, None)}
        self._source_task_pending = False  # a coalesced "source changed" refresh is queued
        self._source: Source = (SOURCE_DROPS, None)  # what the lists show (the app opens on the drops)
        self._loading: set[str] = set()  # shortcuts being verified
        self._silent_verify = False  # the running verification was started by a selection
        self._goto_all_after_verify = False
        self._current_origins: dict[Path, str] | None = None
        self._queued_verify: list[str] = []  # new shortcuts to scan once the running task ends
        #: drops received during a task: (paths, allow_exceed, origins), started when it ends
        self._queued_drops: list[tuple[list[Path], bool, dict[Path, str] | None]] = []
        #: shortcuts shown from a stale cache, waiting for their background verify (volume reachable)
        self._stale_pending: set[str] = set()
        self._backfill_sent: set[str] = set()  # shortcuts whose creation dates were already asked for
        self._queued_deltas: list[tuple[str, object]] = []  # (shortcut, CacheDiff) to apply once idle
        #: the running task is automatic background work a drop may cancel: ("verify", paths) / ("deltas", pairs)
        self._preemptible: tuple[str, list] | None = None
        self._preempted = False  # a drop cancelled the running automatic task: it restarts after the drop
        self._first_flushed = False  # the running task already showed its first streamed rows
        #: verifications a drop / Apply cancelled: (bookmarks, background, auto), restarted when those are done
        self._requeue_verify: list[tuple[list[str] | None, bool, bool]] = []
        self._apply_only: list[str] | None = None  # what that Apply runs (None: the checked items)
        self._apply_after_preempt = False  # Apply was clicked during a verification: it runs once that stops
        self._drop_queued_t0: float | None = None  # when the pending drop was received (instrumentation)
        self._drop_t0: float | None = None  # start of the running/last drop task, until its plan is ready
        self._drop_task = False  # the running task is a drop
        self._task_phase = "working"  # label of the running task (shown while a drop waits for it)
        self._waiting_drops = 0  # dropped items queued behind the running task
        self._drop_first_logged = False
        self._launch_load = False  # the cache load of the launch is running
        self._cached_at_launch: set[str] = set()  # shortcuts that had a cache when the window opened
        self._expanded: set[str] = set()
        self._auto_seen: set[str] = set()
        self._restoring = False
        # progressive listing: rows streamed by the worker are applied in batches, without a reset
        self._focus_list_pending = False  # a drop was made: focus the list once it is shown
        self._picking_paths = False  # the « Select a file » chooser is open
        self._streaming = False  # streamed rows are on screen (Apply says "Analysis in progress")
        self._streamed = False  # the running task streamed rows: its end swaps them for the final ones
        self._inplace_final = False  # an Apply ended: its prebuilt rows are swapped in place (no reset)
        self._stream_counts: Counter = Counter()  # "Analyzing…" rows per origin (for the central page)
        self._partials: list[tuple[str | None, list[RowNode]]] = []
        self._partial_timer = QTimer(self)
        self._partial_timer.setSingleShot(True)
        self._partial_timer.setInterval(PARTIAL_APPLY_MS)
        self._partial_timer.timeout.connect(self._flush_partials)
        self._preferred_view = self._initial_view()  # the user's choice (kept in ui_state)
        self._view = VIEW_FILES if self._preferred_view in _PAGE_VIEWS else self._preferred_view  # opens on Drop
        self._col_widths: dict[str, int] = {
            k: int(v) for k, v in (self._state.get("columns") or {}).items()
            if isinstance(v, int | float)}
        self._configuring_header = False
        self._closed = False
        self._shutdown_done = False
        self._history_dialog: HistoryDialog | None = None
        self._cleanup_dialog: CleanupDialog | None = None
        self._quarantine_dialog: EmptyQuarantineDialog | None = None
        self._dialog_busy = False  # a cleanup dialog is deleting or restoring files
        self._auto_cleanup: tuple[CleanupReport, object] | None = None
        self._progress_key: tuple[str, int] = ("", 0)  # (phase, total) of the footer bar: it never goes back
        self._progress_done = 0
        self._scan_result: ScanResult | None = None
        self._verify_result: VerifyResult | None = None
        self._activity = ScanActivity()
        self._visible_columns = self._initial_columns()

        self.setWindowTitle(f"CleanName {__version__}")
        icon = load_app_icon()
        if icon is not None:
            self.setWindowIcon(icon)
        self.setAcceptDrops(True)
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))  # also for grab()
        self.resize(1180, 720)
        if hasattr(self, "setUnifiedTitleAndToolBarOnMac"):
            self.setUnifiedTitleAndToolBarOnMac(True)

        self.model = FileTreeModel(self.session, self)
        self._coalescer = ResetCoalescer(self)  # one reset per event-loop turn, whoever asks
        self.model.set_coalescer(self._coalescer)
        self.model.set_deferred(True)  # content types are set by the worker, not in the click slot
        self._plan_timer = QTimer(self)  # debounce of the full plan check after content-type changes
        self._plan_timer.setSingleShot(True)
        self._plan_timer.timeout.connect(self._request_plan_check)
        self.proxy = ItemFilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.folder_model = FolderTableModel(self.session, self)
        self.folder_model.set_deferred(True)  # names typed in the folders list are set by the worker too
        self.folder_proxy = FolderFilterProxy(self)
        self.folder_proxy.setSourceModel(self.folder_model)
        self.shortcut_state.prune(self.session.bookmarks)
        self._build_central()
        self._build_actions()
        self._build_header()
        self._build_menus()
        self._build_dock()
        self._build_status_bar()
        install_gui_thread_gc()  # before any thread: no collection off the GUI thread
        self._start_worker()
        self._start_index_worker()
        self._start_volume_monitor()
        # registered after PySide's own exit cleanup, so it runs first: a window never shut down (a script,
        # a failed run_gui) must not reach Qt's destruction with live threads, which aborts the process
        atexit.register(_shutdown_at_exit, weakref.ref(self))
        self._wire()
        self._restore_state()
        self._sync_view_widgets()
        launch_source = self._initial_source()  # read before the sidebar's first selection overwrites it
        self._refresh_shortcuts()  # selects Drop Files or Folders; the saved source is restored below
        self._after_reset()
        self._on_model_changed()
        self._load_cache_at_launch()  # before the selection: the selected shortcut is then not loaded twice
        self._restore_source(launch_source)
        self._launch_remount()

    # -- construction ------------------------------------------------------------------------
    def _initial_source(self) -> Source:
        """The source the window opens on: the saved shortcut if it is still a shortcut, else All shortcuts
        (Drop Files or Folders when there is none). Paths are compared in NFC (older data had NFD copies)."""
        bookmarks = self.session.bookmarks
        saved = self._state.get("selected_source")
        if (isinstance(saved, list) and len(saved) == 2 and saved[0] == SOURCE_SHORTCUT
                and isinstance(saved[1], str)):
            wanted = unicodedata.normalize("NFC", saved[1])
            for bookmark in bookmarks:
                if unicodedata.normalize("NFC", bookmark) == wanted:
                    return (SOURCE_SHORTCUT, bookmark)
        return (SOURCE_ALL, None) if bookmarks else (SOURCE_DROPS, None)

    def _restore_source(self, source: Source) -> None:
        if source != self.shortcuts.selected_source():
            self.shortcuts.select_source(source)

    def _initial_view(self) -> str:
        saved = self._state.get("view")
        return saved if saved in VIEWS else VIEW_FILES

    def _initial_columns(self) -> list[str]:
        saved = self._state.get("columns_visible")
        if isinstance(saved, list) and all(isinstance(k, str) for k in saved):
            known = self._state.get("columns_known")
            if not (isinstance(known, list) and all(isinstance(k, str) for k in known)):
                known = _HISTORICAL_COLUMNS
            # a column the saved state never knew gets its default visibility
            return [k for k in FILE_COLUMNS
                    if k in (COL_ORIGINAL, COL_TRANSFORMED)
                    or (k in saved if k in known else k in DEFAULT_VISIBLE_COLUMNS)]
        return list(DEFAULT_VISIBLE_COLUMNS)

    def _initial_sort(self) -> tuple[str, str]:
        """(column key, "asc" | "desc") saved by the user; the default (Date Added, newest first) otherwise."""
        saved = self._state.get("sort")
        if (isinstance(saved, list) and len(saved) == 2 and saved[0] in FILE_COLUMNS
                and saved[1] in ("asc", "desc")):
            return saved[0], saved[1]
        return _DEFAULT_SORT

    def _apply_initial_sort(self) -> None:
        """Sort the files view (every level of the tree) by the saved or default column."""
        key, order = self._initial_sort()
        self.tree.sortByColumn(FILE_COLUMNS.index(key), Qt.SortOrder.DescendingOrder if order == "desc"
                               else Qt.SortOrder.AscendingOrder)

    def _build_central(self) -> None:
        self.central = CentralArea(self)
        self.empty_state = DropZone("Drop files or folders here", "Choose files or folders, or add a shortcut in the sidebar",
                                 link="Choose files or folders")
        self.empty_state.select_requested.connect(self.choose_paths_dialog)
        self.tree = ItemTreeView()
        self.tree.setModel(self.proxy)
        self.tree.setItemDelegate(RowDelegate(self.tree))
        self.tree.setItemDelegateForColumn(self.model.column_of(COL_CONTENT),
                                           ContentTypeDelegate(self.tree))
        self._apply_initial_sort()
        self.folder_view = ItemTreeView(nested=False)
        self.folder_view.setModel(self.folder_proxy)
        self.folder_view.setItemDelegate(RowDelegate(self.folder_view))
        self.views = QStackedWidget()
        self.views.addWidget(self.tree)
        self.views.addWidget(self.folder_view)
        self.central.addWidget(self.empty_state)
        self.central.addWidget(self.views)
        self.sizes = SizesView(lambda: self.session.library_index, lambda: self.session.bookmarks)
        try:
            self.sizes.set_scale(float(self._state.get("sunburst_scale", 1.0)))
        except (TypeError, ValueError):
            pass
        self.sizes.scale_changed.connect(lambda v: self._state.__setitem__("sunburst_scale", v))
        self.central.addWidget(self.sizes)  # index 2: shown for the Sizes view, even with an empty list
        self.notice = NoticePane()
        self.central.addWidget(self.notice)  # index 3: a source with nothing to list
        self.actions_view = ActionsView()  # index 4: pending actions of the source
        self.actions_view.reveal_requested.connect(self._reveal_path)
        self.actions_view.select_requested.connect(self._select_items)
        self.actions_view.filter_changed.connect(self._on_actions_filter)
        self.actions_view.fix_requested.connect(self.fix_actions)
        self.actions_view.collections_requested.connect(self.turn_collections_on)
        self.central.addWidget(self.actions_view)
        self._pending_actions: list = []

        self.shortcuts = ShortcutsPanel()
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.shortcuts)
        self.banner = StartupBanner()
        self.banner.review_requested.connect(self.review_new_items)
        self.banner.dismissed.connect(self.dismiss_banner)
        self.banner.details_requested.connect(self.show_new_items_details)
        center = QWidget()
        style.ThemeHook(center, lambda t: style.apply_window_background(center, t))
        center_box = self._column = QVBoxLayout(center)  # header on top, footer at the bottom (added later)
        center_box.setContentsMargins(0, 0, 0, 0)
        center_box.setSpacing(0)
        center_box.addWidget(self.banner)  # above the list/DropZone, which keeps all the room
        self.change_banners = PendingActionsBanner()  # yellow: "N folder moves / merges to review", under the blue one
        self.change_banners.review_requested.connect(self.review_pending)
        center_box.addWidget(self.change_banners)
        self.errors_banner = ErrorsBanner()  # red: "N errors", with Fix Errors
        self.errors_banner.review_requested.connect(self.fix_errors)
        center_box.addWidget(self.errors_banner)
        self._structural_key: tuple | None = None
        self.load_bar = LoadBar()
        self.load_bar.button.clicked.connect(self.load_all_shortcuts)
        self.load_all_button = self.load_bar.button
        center_box.addWidget(self.load_bar)
        self.offline_bar = LoadBar("", "Reconnect")  # cached contents of an unreachable volume
        self.offline_bar.button.clicked.connect(self.reconnect_current_source)
        center_box.addWidget(self.offline_bar)
        center_box.addWidget(self.central, 1)
        self.splitter.addWidget(center)
        self.splitter.setCollapsible(0, True)
        self.splitter.setCollapsible(1, False)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([_SIDEBAR_WIDTH, 950])
        style.ThemeWatcher(self.splitter, lambda t: f"QSplitter::handle {{ background: {t.window.name()}; }}")
        self._configure_headers()

    def _action(self, text: str, slot, shortcut: str | list[str] | None = None, *,
                role: QAction.MenuRole | None = None) -> QAction:
        action = QAction(text, self)
        if shortcut:
            keys = shortcut if isinstance(shortcut, list) else [shortcut]
            action.setShortcuts(keys)
        if role is not None:
            action.setMenuRole(role)
        action.triggered.connect(lambda _checked=False: slot())
        return action

    def _build_actions(self) -> None:
        self.act_add_files = self._action("Add Files…", self.add_files_dialog, "Ctrl+O")
        self.act_add_folder = self._action("Add Folder…", self.add_folder_dialog, "Ctrl+Shift+O")
        self.act_verify = self._action("Refresh", self.verify, "Ctrl+R")
        self.act_apply = self._action("Apply", self.apply, ["Ctrl+Return", "Ctrl+Enter"])
        self.act_reanalyze = self._action("Re-analyze Names", self.reanalyze)
        self.act_lookup = self._action("Look Up Online", self.look_up_online)
        self.act_close = self._action("Close", self.close, "Ctrl+W")
        self.act_about = self._action("About CleanName", self._about, role=QAction.MenuRole.AboutRole)
        self.act_settings = self._action("Settings…", self.open_preferences, "Ctrl+,",
                                         role=QAction.MenuRole.PreferencesRole)
        self.act_naming = self._action("Naming Format…", self.open_naming_dialog)
        self.act_watch = self._action("Watched Folders…", self.show_watched_folders)
        self.act_history = self._action("History…", self.show_history, "Ctrl+Shift+H")
        self.act_open_error_log = self._action("Open Error Log", self.open_error_log)
        self.act_show_logs = self._action("Show Logs in Finder", self.show_logs_in_finder)
        self.act_check_updates = self._action("Check for Updates…", lambda: self.updater.check())
        self.act_quit = self._action("Quit CleanName", self._quit, "Ctrl+Q", role=QAction.MenuRole.QuitRole)

        self.view_group = QActionGroup(self)
        self.view_group.setExclusive(True)
        self.view_actions: dict[str, QAction] = {}
        for number, view in enumerate(VIEWS, start=1):
            action = QAction(_VIEW_LABELS[view], self)
            action.setCheckable(True)
            action.setShortcut(f"Ctrl+{number}")
            action.triggered.connect(lambda _c=False, v=view: self.set_view(v))
            self.view_group.addAction(action)
            self.view_actions[view] = action

        self.act_clean = self._action("Clean Directory…", self.clean_current_source, "Ctrl+Shift+K")
        self.act_empty_quarantine = self._action("Empty Quarantine…", self.empty_quarantine_dialog)
        self.act_undo = self._action("Undo Last Apply", self.undo_last, "Ctrl+Z")
        self.act_edit = self._action("Edit Name", self.edit_name, "F2")
        self.act_reset = self._action("Reset Name", self.reset_names)
        self.act_ignore = self._action("Ignore", lambda: self.set_selected_ignored(True))
        self.act_unignore = self._action("Stop Ignoring", lambda: self.set_selected_ignored(False))
        self.act_remove = self._action("Remove from List", self.remove_selected,
                                       ["Backspace", "Delete", "Ctrl+Backspace"])
        for action in (self.act_undo, self.act_edit, self.act_remove):
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.tree.addAction(action)
            self.folder_view.addAction(action)
        self.act_select_all = self._action("Select All", self.select_all_rows, "Ctrl+A")
        self.act_check_all = self._action("Check All", lambda: self.set_source_checked(True))
        self.act_uncheck_all = self._action("Uncheck All", lambda: self.set_source_checked(False))
        self.act_copy_original = self._action("Copy Original Name", lambda: self._copy(0))
        self.act_copy_new = self._action("Copy New Name", lambda: self._copy(1), "Ctrl+C")
        self.act_copy_source = self._action("Copy Source Path", lambda: self._copy(2), "Ctrl+Alt+C")
        self.act_copy_dest = self._action("Copy Destination Path", lambda: self._copy(3))
        self.act_reveal = self._action("Reveal in Finder", self.reveal_in_finder)
        self.act_reanalyze_selected = self._action("Reset Edits and Re-analyze Selected", self.reanalyze_selected)
        self.act_find = self._action("Find", lambda: (self.search.setFocus(), self.search.selectAll()),
                                     "Ctrl+F")
        self.act_shortcuts = self._action("Show Shortcuts", self.toggle_shortcuts, "Ctrl+Alt+S")
        self.act_shortcuts.setCheckable(True)
        self.act_shortcuts.setChecked(True)
        self.act_toggle_sidebar = self._action("Hide Shortcuts", self.toggle_shortcuts)

    def _build_header(self) -> None:
        self.header = HeaderBar([_VIEW_LABELS[v] for v in VIEWS], TYPE_FILTERS, STATUS_FILTERS)
        self.segmented = self.header.segmented
        self.header.collection_button.clicked.connect(self.show_collections)
        for button, view in zip(self.segmented.buttons, VIEWS, strict=True):
            button.setToolTip(f"{_VIEW_LABELS[view]} ({self.view_actions[view].shortcut().toString()})")
        self.segmented.selected.connect(lambda i: self.view_actions[VIEWS[i]].trigger())
        self.search = self.header.search
        self.apply_button = self.header.apply_button
        self.type_combo = self.header.type_combo
        self.status_combo = self.header.status_combo
        self.clean_button = self.header.clean_button
        self.naming_button = self.header.naming_button
        self.naming_button.clicked.connect(self.act_naming.trigger)
        self.verify_button = self.header.verify_button
        self.clean_button.clicked.connect(self.act_clean.trigger)
        self.verify_button.clicked.connect(self.act_verify.trigger)
        self.header.set_menu(self._build_header_menu())
        self._column.insertWidget(0, self.header)
        self.setCentralWidget(self.splitter)  # the sidebar spans the full height

    def _header_menu_entries(self) -> list[QAction | None]:
        """Entries of the ⚙ menu (None: separator). Add new ones here."""
        return [self.act_settings, self.act_naming, self.act_watch, self.act_history, self.act_undo, None,
                self.act_clean, self.act_empty_quarantine, None,
                self.act_open_error_log, self.act_show_logs, None,
                self.act_toggle_sidebar, self.act_about]

    def _build_header_menu(self) -> QMenu:
        menu = QMenu(self)
        for entry in self._header_menu_entries():
            if entry is None:
                menu.addSeparator()
            else:
                menu.addAction(entry)
        self.header_menu = menu
        return menu

    def _build_menus(self) -> None:
        bar = self.menuBar()
        app_menu = bar.addMenu("CleanName")
        app_menu.addAction(self.act_about)
        app_menu.addAction(self.act_settings)
        app_menu.addAction(self.act_naming)
        app_menu.addAction(self.act_quit)
        file_menu = bar.addMenu("File")
        file_menu.addAction(self.act_add_files)
        file_menu.addAction(self.act_add_folder)
        file_menu.addSeparator()
        file_menu.addAction(self.act_verify)
        file_menu.addAction(self.act_reanalyze)
        file_menu.addAction(self.act_lookup)
        file_menu.addAction(self.act_apply)
        file_menu.addSeparator()
        file_menu.addAction(self.act_clean)
        file_menu.addAction(self.act_empty_quarantine)
        file_menu.addAction(self.act_watch)
        file_menu.addSeparator()
        file_menu.addAction(self.act_close)
        edit_menu = bar.addMenu("Edit")
        edit_menu.addAction(self.act_undo)
        edit_menu.addSeparator()
        for action in self._edit_actions():
            if action is None:
                edit_menu.addSeparator()
            else:
                edit_menu.addAction(action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.act_select_all)
        edit_menu.addAction(self.act_find)
        view_menu = bar.addMenu("View")
        for view in VIEWS:
            view_menu.addAction(self.view_actions[view])
        view_menu.addSeparator()
        view_menu.addAction(self.act_shortcuts)
        self.view_menu = view_menu
        columns_menu = view_menu.addMenu("Columns")
        self.column_actions: dict[str, QAction] = {}
        for key in _OPTIONAL_COLUMNS:
            action = QAction(HEADERS[key], self)
            action.setCheckable(True)
            action.setChecked(key in self._visible_columns)
            action.toggled.connect(lambda checked, k=key: self.set_column_visible(k, checked))
            columns_menu.addAction(action)
            self.column_actions[key] = action
        window_menu = bar.addMenu("Window")
        window_menu.addAction(self.act_history)
        self._filter_actions: dict[QComboBox, list[QAction]] = {}
        view_menu.addSeparator()
        filter_menu = view_menu.addMenu("Filter")
        self._filter_menu = filter_menu
        self._add_filter_submenu(filter_menu, "Type", TYPE_FILTERS, self.type_combo)
        self._add_filter_submenu(filter_menu, "Status", STATUS_FILTERS, self.status_combo)
        help_menu = bar.addMenu("Help")
        help_menu.addAction(self.act_check_updates)
        help_menu.addSeparator()
        help_menu.addAction(self.act_show_logs)
        help_menu.addAction(self.act_open_error_log)

    def _edit_actions(self) -> list[QAction | None]:
        return [self.act_edit, self.act_reset, self.act_ignore, self.act_unignore, self.act_remove, None,
                self.act_check_all, self.act_uncheck_all, None,
                self.act_copy_original, self.act_copy_new, self.act_copy_source,
                self.act_copy_dest, None, self.act_reveal, self.act_reanalyze_selected]

    def _add_filter_submenu(self, parent: QMenu, title: str, entries: list[tuple[str, str]],
                            combo: QComboBox) -> None:
        menu = parent.addMenu(title)
        group = QActionGroup(self)
        group.setExclusive(True)
        actions: list[QAction] = []
        for index, (label, _key) in enumerate(entries):
            action = QAction(label, self)
            action.setCheckable(True)
            action.setChecked(index == combo.currentIndex())
            action.triggered.connect(lambda _c=False, i=index: combo.setCurrentIndex(i))
            group.addAction(action)
            menu.addAction(action)
            actions.append(action)
        self._filter_actions[combo] = actions
        combo.currentIndexChanged.connect(lambda i, a=actions: a[i].setChecked(True))

    def _build_dock(self) -> None:
        self.details = DetailsPanel()
        self.dock = QDockWidget("Details", self)
        self.dock.setObjectName("detailsDock")
        self.dock.setWidget(self.details)
        self.setTabOrder(self.shortcuts.list, self.tree)
        self.setTabOrder(self.tree, self.details)
        self.dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        self.dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.act_details = self.dock.toggleViewAction()
        self.act_details.setText("Show Details")
        self.act_details.setShortcut("Ctrl+I")
        self.view_menu.insertAction(self.view_menu.actions()[-2], self.act_details)

    def _build_status_bar(self) -> None:
        bar = self.footer = FooterBar()  # bottom of the right column, not QMainWindow's status bar
        self._column.addWidget(bar)
        bar.setSizeGripEnabled(False)
        bar.setContentsMargins(style.PAGE_MARGIN, 4, style.PAGE_MARGIN, 4)
        self.counts_label = QLabel()  # the status counters are links that set the Status filter
        self.counts_label.setTextFormat(Qt.TextFormat.RichText)
        self.counts_label.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse
                                                  | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.counts_label.linkActivated.connect(self._filter_status)
        def themed(t) -> None:  # the link colour is part of the text: render it again
            self.counts_label.setStyleSheet(f"color: {style.css(t.dim)};")
            if hasattr(self, "model"):
                self._render_counts()

        style.ThemeHook(self.counts_label, themed)
        self.progress_label = QLabel()
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximumWidth(180)
        self.progress_bar.setTextVisible(False)
        self.cancel_button = QPushButton("Cancel")
        for widget in (self.progress_label, self.progress_bar, self.cancel_button):
            widget.setVisible(False)
            bar.addPermanentWidget(widget)
        bar.addPermanentWidget(self.counts_label)
        self.undo_button = ControlButton("Undo")  # shown after a successful Apply
        self.undo_button.setToolTip("Undo the last Apply (⌘Z)")
        self.undo_button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.undo_button.clicked.connect(self.act_undo.trigger)
        self.undo_button.setVisible(False)
        bar.addPermanentWidget(self.undo_button)
        self.clear_button = ControlButton("Clear List")  # Drops only: empties the list
        self.clear_button.setToolTip("Empty the Drops list — files on disk are not touched")
        self.clear_button.clicked.connect(self.clear_drops)
        bar.addPermanentWidget(self.clear_button)
        self.clear_button.setVisible(False)

    def statusBar(self) -> FooterBar:  # noqa: N802
        return self.footer

    def _start_worker(self) -> None:
        self._thread = QThread(self)
        self._thread.setObjectName("cleanname-worker")
        self.worker = AnalysisWorker(self.session)
        self.worker.moveToThread(self._thread)
        self.worker.progress.connect(self._on_progress)
        self.worker.scan_activity.connect(self._on_scan_activity)
        self.worker.partial_rows.connect(self._on_partial_rows)
        self.worker.scan_finished.connect(self._on_scan_finished)
        self.worker.verify_finished.connect(self._on_verify_finished)
        self.worker.cache_loaded.connect(self._on_cache_loaded)
        self.worker.delta_applied.connect(self._on_delta_applied)
        self.worker.added_filled.connect(self._on_added_filled)
        self.worker.apply_finished.connect(self._on_apply_finished)
        self.worker.lookup_finished.connect(self._on_lookup_finished)
        self.worker.auto_cleanup_finished.connect(self._on_auto_cleanup_finished)
        self.worker.undo_finished.connect(self._on_undo_finished)
        self.worker.edit_finished.connect(self._on_edit_finished)
        self.worker.type_applied.connect(self._on_type_applied)
        self.worker.plan_ready.connect(self._on_plan_ready)
        self.worker.finished.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self._thread.start()

    # -- volumes: which shortcut folders are reachable (own thread; the UI only reads the cache) ----
    def _start_volume_monitor(self) -> None:
        self.volumes = VolumeMonitor(self)
        self._in_refresh = False
        self.volumes.availability_changed.connect(self._on_availability_changed)
        self.volumes.volume_info.connect(self._on_volume_info)
        self.volumes.availability_known.connect(self._on_availability_known)
        self.volumes.checked.connect(self._on_volumes_checked)
        self.volumes.remount_started.connect(self._on_remount_started)
        self.volumes.remount_finished.connect(self._on_remount_finished)
        self._startup_waiting: set[str] = set()  # shortcuts whose first reachability answer the startup check awaits
        self._manual_reconnect = False
        self._remount_waiting: dict[str, str] = {}  # shortcut -> mount URL, until the monitor's first answer for it
        self._remounted: set[str] = set()  # volumes already mounted again at this launch
        for path in self.session.bookmarks:
            record = self.shortcut_state.get(path)
            if record is not None:
                self.volumes.hints[path] = record.dev
        self.session.is_origin_available = self._is_available  # cached answer: no disk call from a worker
        self.volumes.watch(lambda: self.volumes.recheck_all())
        self.volumes.start_polling()  # reachable shortcuts every 10 s, unreachable ones every 30 s

    def _is_available(self, path: str) -> bool:
        """Last known reachability of a shortcut, read from the monitor's cache: never a disk call (unknown
        counts as available and is asked for in the background)."""
        return self.volumes.is_available(str(path))

    def _has_cache(self, path: str) -> bool:
        """Is the content of a shortcut cached? An offline one is answered from the launch's listing
        (no disk call on the UI thread); a reachable one asks the cache."""
        return path in self._cached_at_launch or (
            self._is_available(path) and self.session.has_cache(path, allow_stale=True))

    def _launch_remount(self) -> None:
        """Once per launch: mount again, silently, the network shortcuts the monitor finds unreachable. Its
        first answer decides (:meth:`_on_volumes_checked`); the remount makes no probe of its own."""
        for path in self.session.bookmarks:
            record = self.shortcut_state.get(path)
            if record is not None and record.mount_url:
                self._remount_waiting[path] = record.mount_url
        self._remount_down([p for p in self._remount_waiting if self.volumes.is_known(p)])  # answered already
        self.volumes.refresh(list(self._remount_waiting))  # the others: asked, unless their check is on its way

    @Slot(object)
    def _on_volumes_checked(self, result: dict) -> None:
        self._remount_down(list(result))

    def _remount_down(self, paths: list[str]) -> None:
        """Mount again, once per volume, the awaited shortcuts among ``paths`` that were found unreachable."""
        down: dict[str, str] = {}
        for path in paths:
            url = self._remount_waiting.pop(path, None)
            if url and volume_state.volume_key(path) not in self._remounted and not self.volumes.is_available(path):
                down[path] = url
        keys = {volume_state.volume_key(p) for p in down}
        for path in [p for p in self._remount_waiting if volume_state.volume_key(p) in keys]:
            down[path] = self._remount_waiting.pop(path)  # the volume's other shortcuts: tested again once it is mounted
        self._remounted.update(keys)
        if down:
            self.volumes.remount(down, only_offline=False)

    def reconnect_shortcuts(self, paths: list[str]) -> None:
        """Reconnect action: mount the volumes of these shortcuts again (in the background)."""
        urls = {}
        for path in paths:
            record = self.shortcut_state.get(path)
            if record is not None and record.mount_url:
                urls[path] = record.mount_url
        if not urls:
            self.statusBar().showMessage("No network address is known for this shortcut yet.", 6000)
            return
        self._manual_reconnect = True
        names = sorted({Path(volumes.volume_root(p) or p).name or p for p in urls})
        self.statusBar().showMessage(f"Reconnecting to {', '.join(names)}…")  # until the answer arrives
        self.volumes.remount(urls, only_offline=False)

    def reconnect_current_source(self) -> None:
        self.reconnect_shortcuts(self._offline_shortcuts())

    def _offline_shortcuts(self) -> list[str]:
        """Unreachable shortcuts of the source on screen."""
        kind, path = self._source
        if kind == SOURCE_SHORTCUT and path:
            candidates = [path]
        elif kind == SOURCE_ALL:
            candidates = list(self.session.bookmarks)
        else:
            return []
        return [p for p in candidates if not self._is_available(p)]

    @Slot(str)
    def _on_remount_started(self, name: str) -> None:
        if self._manual_reconnect and not self._closed:
            self.statusBar().showMessage(f"Reconnecting to {name}…")

    @Slot(str, bool)
    def _on_remount_finished(self, name: str, ok: bool) -> None:
        if self._manual_reconnect and not self._closed:
            self.statusBar().showMessage(
                f"Reconnected to {name}." if ok else f"Could not reconnect to {name} (is the NAS on the network?).",
                8000)

    @Slot(str, bool)
    def _on_availability_known(self, path: str, available: bool) -> None:
        """First answer for a path: the startup check that waited for it can go on; a dropped one is sorted."""
        if not self._closed and self._dropped_cache is not None and Path(path) in self._dropped_cache[0]:
            self._dropped_cache = None  # folder or not: recomputed from the answer
            self._update_actions()
        if path in self._stale_pending and not self._closed:
            QTimer.singleShot(0, self._run_queued_verify)  # a stale cache waits for this answer
        if available:
            self._request_added_backfill()
        if path in self._startup_waiting:
            self._startup_waiting.discard(path)
            if not self._startup_waiting and not self._closed:
                self._start_startup_index()

    @Slot(str, object, object)
    def _on_volume_info(self, path: str, url: object, dev: object) -> None:
        """What a reachable shortcut is mounted from (found off the UI thread): remembered for remounts."""
        if self._closed or path not in self.session.bookmarks:
            return
        record = self.shortcut_state.get(path)
        if record is None:
            record = ShortcutRecord()
            self.shortcut_state.set(path, record)
        new_url = url if isinstance(url, str) else record.mount_url  # a local answer keeps a known URL
        new_dev = dev if isinstance(dev, int) else record.dev
        if (record.mount_url, record.dev) != (new_url, new_dev):
            record.mount_url, record.dev = new_url, new_dev
            self._save_shortcut_state()

    @Slot(str, bool)
    def _on_availability_changed(self, path: str, available: bool) -> None:
        if self._in_refresh or self._closed or path not in self.session.bookmarks:
            return
        record = self.shortcut_state.get(path)
        if available and record is not None and record.missing:  # not sticky
            record.missing = False
            self._save_shortcut_state()
        self._refresh_shortcuts(check=False)
        self._on_model_changed()
        if available and path in self._stale_pending:  # reachable again: verify it now
            QTimer.singleShot(0, self._run_queued_verify)
        if available:
            self._request_added_backfill()

    # -- library index (own thread, never sets _busy) ------------------------------------------
    def _start_index_worker(self) -> None:
        self._index_worker = IndexWorker(self.session.library_index, diff_of=self.session.cache_diff)
        self._index_runner = WorkerThread(self._index_worker, self, "cleanname-index")
        self._index_running = False
        self._index_queue: list[str] = []
        self._index_results: list[IndexResult] = []
        self._index_worker.shortcut_indexed.connect(self._on_shortcut_indexed)
        self._index_worker.progress.connect(self._on_index_progress)
        self._index_worker.cache_diff.connect(self._on_cache_diff)
        self.reindex_finished.connect(self._on_startup_index_done)
        self._index_worker.finished.connect(self._on_index_finished)
        self._index_worker.failed.connect(self._on_index_failed)

    def reindex_shortcuts(self, paths: list[str] | None = None) -> None:
        """Walk the shortcuts (None: all of them) into the library index, in the background.

        The window stays usable. A request made while a walk runs is queued; ``reindex_finished``
        is emitted with the list of results once everything requested has been walked.
        """
        targets = [str(Path(p).expanduser().absolute()) for p in (self.session.bookmarks if paths is None else paths)]
        if self._closed:
            return
        if self._index_running:
            self._index_queue.extend(t for t in targets if t not in self._index_queue)
            return
        if not targets:
            self.reindex_finished.emit([])
            return
        self._index_running = True
        self.sizes.set_indexing(True)
        self._index_results = []
        self._index_worker.index(targets)

    @Slot(object)
    def _on_shortcut_indexed(self, result: IndexResult) -> None:
        self._index_results.append(result)

    @Slot(str)
    def _on_index_failed(self, message: str) -> None:
        log.warning("%s", message)

    @Slot(bool)
    def _on_index_finished(self, cancelled: bool) -> None:
        self._index_running = False
        results, self._index_results = self._index_results, []
        queued, self._index_queue = self._index_queue, []
        if queued and not cancelled and not self._closed:
            self._index_running = True
            self._index_results = results
            self._index_worker.index(queued)
            return
        self.sizes.set_indexing(False)
        self.reindex_finished.emit(results)

    def _wire(self) -> None:
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        self.type_combo.currentIndexChanged.connect(
            lambda _i: self.proxy.set_type_filter(self.type_combo.currentData()))
        self.status_combo.currentIndexChanged.connect(
            lambda _i: self.proxy.set_status_filter(self.status_combo.currentData()))
        # after the proxies are filtered: the empty state and the hidden count of Apply read them
        for combo in (self.type_combo, self.status_combo):
            combo.currentIndexChanged.connect(lambda _i: self._on_filters_changed())
        self.notice.button.clicked.connect(lambda: self._notice_action())
        self.cancel_button.clicked.connect(self.worker.cancel)
        self.apply_button.clicked.connect(self.apply)
        for view in (self.tree, self.folder_view):
            view.edit_requested.connect(self.edit_name)
            view.customContextMenuRequested.connect(lambda pos, v=view: self._context_menu(v, pos))
            selection = view.selectionModel()
            selection.selectionChanged.connect(lambda *_: self._on_selection_changed())
            selection.currentChanged.connect(lambda *_: self._on_selection_changed())
            view.header().sectionResized.connect(
                lambda col, old, new, v=view: self._on_section_resized(v, col, old, new))
        self.proxy.modelAboutToBeReset.connect(self._remember_expanded)
        self.proxy.modelReset.connect(self._after_reset)
        self.folder_proxy.modelReset.connect(self._configure_headers)
        self.tree.expanded.connect(lambda idx: self._track_expansion(idx, True))
        self.tree.collapsed.connect(lambda idx: self._track_expansion(idx, False))
        self.model.edited.connect(self._on_files_edited)
        self.model.content_type_requested.connect(self._request_content_type)
        self.model.name_requested.connect(self._request_name)
        self.folder_model.name_requested.connect(self._request_name)
        self.folder_model.edited.connect(self._on_folders_edited)
        self.model.set_check_queue(self._check_overlay, None)
        self.folder_model.set_check_queue(self._check_overlay, None)
        self.model.checks_changed.connect(self._on_checks_changed)
        self.folder_model.checks_changed.connect(self._on_checks_changed)
        self.tree.check_toggle_requested.connect(self.toggle_selected_checks)
        self.folder_view.check_toggle_requested.connect(self.toggle_selected_checks)
        self.tree.check_header.toggle_requested.connect(self.toggle_visible_checks)
        self.folder_view.check_header.toggle_requested.connect(self.toggle_visible_checks)
        for proxy in (self.proxy, self.folder_proxy):
            for signal in (proxy.modelReset, proxy.layoutChanged, proxy.rowsInserted, proxy.rowsRemoved):
                signal.connect(self._schedule_header_sync)
        self.dock.visibilityChanged.connect(lambda _v: self._refresh_details())
        self.splitter.splitterMoved.connect(lambda *_: self._sync_sidebar_action())
        self.shortcuts.add_requested.connect(self.add_shortcut_dialog)
        self.shortcuts.add_magic_requested.connect(self.add_magic_folder_dialog)
        self.shortcuts.remove_requested.connect(self.remove_shortcuts)
        self.shortcuts.verify_requested.connect(lambda paths: self.verify(paths or None))
        self.shortcuts.folders_dropped.connect(self.add_and_scan_shortcuts)
        self.shortcuts.shortcut_selected.connect(self._on_source_selected)
        self.shortcuts.reveal_requested.connect(self.reveal_shortcut)
        self.shortcuts.reconnect_requested.connect(lambda path: self.reconnect_shortcuts([path]))
        self.shortcuts.clean_requested.connect(lambda path: self.clean_directory([Path(path)]))
        self.shortcuts.list.itemSelectionChanged.connect(self._update_actions)
        self.sizes.rescan_requested.connect(lambda paths: self.reindex_shortcuts(paths))
        self.sizes.reveal_requested.connect(self.reveal_shortcut)
        self.sizes.clean_requested.connect(lambda path: self.clean_directory([Path(path)]))
        self.reindex_finished.connect(lambda _results: self.sizes.refresh())

    # -- state -------------------------------------------------------------------------------
    def _restore_state(self) -> None:
        geometry = self._state.get("geometry")
        if isinstance(geometry, str):
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
        self.dock.setVisible(bool(self._state.get("details_visible", False)))
        sizes = self._state.get("splitter")
        if isinstance(sizes, list) and len(sizes) == 2 and all(isinstance(s, int) for s in sizes):
            self.splitter.setSizes(sizes)
        self.shortcuts.setVisible(bool(self._state.get("shortcuts_visible", True)))
        self.act_shortcuts.setChecked(self.shortcuts.isVisibleTo(self))
        self._sync_sidebar_action()

    def _save_state(self) -> None:
        self._state.update({
            "geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
            "columns": dict(self._col_widths),
            "details_visible": self.dock.isVisibleTo(self),
            "columns_visible": list(self._visible_columns),
            "columns_known": list(FILE_COLUMNS),
            "splitter": [int(s) for s in self.splitter.sizes()],
            "shortcuts_visible": self.shortcuts.isVisibleTo(self),
            "view": self._preferred_view,
            "selected_source": list(self._source),
            "selected_shortcut": self.shortcuts.selected_path(),
        })
        header = self.tree.header()
        if 0 <= header.sortIndicatorSection() < len(FILE_COLUMNS):
            self._state["sort"] = [FILE_COLUMNS[header.sortIndicatorSection()],
                                   "desc" if header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder else "asc"]
        save_ui_state(self._state, self._state_path)

    def _last_dir(self) -> str:
        saved = self._state.get("last_dir")
        if isinstance(saved, str) and saved:
            return saved  # the file dialog falls back by itself when the folder is gone
        return str(Path.home() / "Downloads")

    def _remember_dir(self, folder: Path) -> None:
        self._state["last_dir"] = str(folder)

    # -- headers -----------------------------------------------------------------------------
    def _configure_headers(self) -> None:
        self._configuring_header = True
        try:
            for view, columns in ((self.tree, self.model.columns()),
                                  (self.folder_view, self.folder_model.columns())):
                header = view.header()
                for col, key in enumerate(columns):
                    if view is self.tree:
                        view.setColumnHidden(col, key not in self._visible_columns)
                    if key in _STRETCHED:
                        header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
                    else:
                        header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
                        header.resizeSection(col, self._col_widths.get(key, _DEFAULT_WIDTHS.get(key, 100)))
        finally:
            self._configuring_header = False

    def set_column_visible(self, key: str, visible: bool) -> None:
        """Show or hide an optional column of the files view (kept in ui_state.json)."""
        if key not in _OPTIONAL_COLUMNS:
            return
        if visible and key not in self._visible_columns:
            self._visible_columns.append(key)
            self._visible_columns.sort(key=FILE_COLUMNS.index)
        elif not visible and key in self._visible_columns:
            self._visible_columns.remove(key)
        action = self.column_actions.get(key)
        if action is not None and action.isChecked() != visible:
            action.setChecked(visible)
        self._configure_headers()

    def _on_section_resized(self, view: ItemTreeView, col: int, _old: int, new: int) -> None:
        if self._configuring_header or view is not self.tree or col >= len(self.model.columns()):
            return
        key = self.model.column_key(col)
        if key not in _STRETCHED:
            self._col_widths[key] = new

    # -- expansion of the files tree -----------------------------------------------------------
    def _file_rows(self, parent: QModelIndex = QModelIndex()) -> list[tuple[QModelIndex, MediaItem]]:  # noqa: B008
        """Rows that are files (any depth, below folder rows too), with their proxy index."""
        out = []
        for row in range(self.proxy.rowCount(parent)):
            index = self.proxy.index(row, 0, parent)
            item = self.model.node_item(self.proxy.mapToSource(index))
            if item is not None:
                out.append((index, item))
            if self.proxy.hasChildren(index):
                out.extend(self._file_rows(index))
        return out

    def _track_expansion(self, index: QModelIndex, expanded: bool) -> None:
        if self._restoring:
            return
        group = self.model.group_id(self.proxy.mapToSource(index))
        if group is not None:  # folder rows are open unless the user closed them
            (self._collapsed_groups.discard if expanded else self._collapsed_groups.add)(group)
            return
        item = self.model.node_item(self.proxy.mapToSource(index))
        if item is not None:
            (self._expanded.add if expanded else self._expanded.discard)(item.id)

    def _remember_expanded(self) -> None:
        for index, item in self._file_rows():
            if self.proxy.hasChildren(index):
                (self._expanded.add if self.tree.isExpanded(index) else self._expanded.discard)(item.id)

    def _after_reset(self) -> None:
        """Re-expand what was open, and open the rows that need a look (once per row)."""
        self._configure_headers()
        for item in self.model.problem_roots():
            if item.id not in self._auto_seen:
                self._auto_seen.add(item.id)
                self._expanded.add(item.id)
        self._restoring = True
        try:
            self._expand_groups(QModelIndex())
            for index, item in self._file_rows():
                if item.id in self._expanded and self.proxy.hasChildren(index):
                    self.tree.expand(index)
        finally:
            self._restoring = False

    def _expand_groups(self, parent: QModelIndex) -> None:
        """Open the folder rows (all levels) that the user did not close."""
        for row in range(self.proxy.rowCount(parent)):
            index = self.proxy.index(row, 0, parent)
            group = self.model.group_id(self.proxy.mapToSource(index))
            if group is None:
                continue
            if group not in self._collapsed_groups:
                self.tree.expand(index)
            self._expand_groups(index)

    # -- selection helpers -------------------------------------------------------------------
    @property
    def active_view(self) -> ItemTreeView | None:
        """The list on screen (None in the Sizes view, which has no rows)."""
        if self._view == VIEW_FILES:
            return self.tree
        return self.folder_view if self._view == VIEW_FOLDERS else None

    def selected_items(self) -> list[MediaItem]:
        """Items of the selected rows (folders view: the real folders only)."""
        view = self.active_view
        if view is None:
            return []
        rows = sorted(view.selectionModel().selectedRows(0), key=lambda i: (i.parent().row(), i.row()))
        items: list[MediaItem] = []
        for index in rows:
            if view is self.tree:
                item = self.model.node_item(self.proxy.mapToSource(index))
            else:
                item = self.folder_model.row_at(self.folder_proxy.mapToSource(index).row()).item
            if item is not None:
                items.append(item)
        return items

    def _selected_rows(self) -> list[tuple[Path, str, str, Path]]:
        """(source, original name, transformed name, destination) of the selected rows."""
        view = self.active_view
        if view is None:
            return []
        out = []
        for index in view.selectionModel().selectedRows(0):
            if view is self.tree:
                item = self.model.node_item(self.proxy.mapToSource(index))
                if item is not None:
                    out.append((item.source, item.source.name, item.final_name, target_path_of(item)))
            else:
                row = self.folder_model.row_at(self.folder_proxy.mapToSource(index).row())
                name = self.folder_model.transformed_text(row)
                out.append((row.path, "" if row.virtual else row.path.name, name,
                            row.target or row.path))
        return out

    def _current_item(self) -> MediaItem | None:
        view = self.active_view
        index = view.currentIndex() if view is not None else QModelIndex()
        if index.isValid() and self._view == VIEW_FILES:
            return self.model.node_item(self.proxy.mapToSource(index))
        selected = self.selected_items()
        return selected[0] if selected else None

    # -- busy / actions ----------------------------------------------------------------------
    @property
    def is_busy(self) -> bool:
        return self._busy

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.model.set_editable(not busy)
        self.folder_model.set_editable(not busy)
        sink = self._queue_checks if busy and not self._executing else None  # Apply / Undo refuse toggles
        self.model.set_check_queue(self._check_overlay, sink)
        self.folder_model.set_check_queue(self._check_overlay, sink)
        for widget in (self.progress_label, self.progress_bar, self.cancel_button):
            widget.setVisible(busy)
        self.shortcuts.set_enabled_actions(not busy)
        self._update_actions()
        if not busy and hasattr(self, "tree"):
            self._schedule_header_sync()  # skipped while busy

    def _verify_running(self) -> bool:
        """A verification is running: a drop or Apply cancels it and it restarts afterwards."""
        return self._busy and self._preemptible is not None and self._preemptible[0] in ("verify", "uverify")

    def _update_actions(self) -> None:
        busy = self._busy
        view = self.active_view if hasattr(self, "tree") else None
        selected = bool(view.selectionModel().selectedRows()) if view is not None else False
        pending = self._apply_count()
        held = ""
        if pending == 0:  # nothing runs now, but operations wait: never say "Nothing to apply"
            held = ("Waiting for refresh" if self._stale_count()
                    else "Waiting for volume" if self._offline_count()
                    else "Nothing selected" if self._memo("available", self._available_count) else "")
        hidden = self._hidden_count(pending)
        self.header.set_pending(pending, held, hidden)
        self.apply_button.setToolTip(self._apply_tooltip(pending, hidden))
        # while the plan is being checked the count is unknown (None) but Apply stays available
        can_apply = (not busy or self._verify_running()) and (
            pending > 0 if pending is not None
            else bool(self._accepted_ids(self.session.plan, self._count_key())))  # cached with the count
        self.apply_button.setEnabled(can_apply)
        self.act_apply.setEnabled(can_apply)
        for action in (self.act_add_files, self.act_add_folder, self.act_undo, self.act_settings,
                       self.act_naming, self.act_clean, self.act_empty_quarantine):
            action.setEnabled(not busy)
        self.act_verify.setEnabled(not busy and bool(self.session.bookmarks))
        self.verify_button.setEnabled(self.act_verify.isEnabled())
        self.naming_button.setEnabled(self.act_naming.isEnabled())
        self.clean_button.setEnabled(not busy and (self._source[0] != SOURCE_DROPS or bool(self._dropped_dirs())))
        self.clean_button.setToolTip(self._clean_tooltip())
        self._update_clear_button()
        self.load_bar.button.setEnabled(not busy)
        self.act_reanalyze.setEnabled(not busy and bool(self.session.items))
        self.act_lookup.setEnabled(not busy and bool(self.session.items)
                                   and self.settings.metadata.online_enabled and bool(tmdb_token()))
        for action in (self.act_edit, self.act_reset, self.act_reanalyze_selected):
            action.setEnabled(not busy and selected)
        checks_ok = not busy and view is not None and bool(self.session.items)
        self.act_check_all.setEnabled(checks_ok)
        self.act_uncheck_all.setEnabled(checks_ok)
        self.act_remove.setEnabled(not busy and selected and self._view == VIEW_FILES)
        chosen = self.selected_items() if selected else []
        self.act_ignore.setEnabled(any(i.content_override != "ignore" for i in chosen))
        self.act_unignore.setEnabled(any(i.content_override == "ignore" for i in chosen))
        if hasattr(self, "sizes"):
            self.sizes.set_clean_enabled(not busy)
        for action in (self.act_copy_original, self.act_copy_new, self.act_copy_source,
                       self.act_copy_dest, self.act_reveal):
            action.setEnabled(selected)

    def _on_selection_changed(self) -> None:
        self._update_actions()
        self._refresh_details()

    def _on_model_changed(self) -> None:
        self._sync_central()
        self._refresh_counts()
        self._update_structural()
        self._update_clear_button()

    def _update_structural(self) -> None:
        """Pending actions of the source on screen (cached plan only): banner count and Actions page."""
        plan = self.session.plan
        if plan is None:
            self._pending_actions = []
            self._structural_key = None
        elif not self._plan_stale:
            key = (id(plan), len(plan.operations), self._source, self.session.user_edits.version,
                   sum(op.selected for op in plan.operations), id(self.session.actions_by_origin),
                   len(self.session.items))
            if key != self._structural_key:
                self._structural_key = key
                self._pending_actions = self._source_actions(plan)
        self._refresh_pending_ui()

    def _source_actions(self, plan) -> list:
        cached = self.session.actions_by_origin  # computed with the plan, off the UI thread
        kind, path = self._source
        if cached is not None:
            slot = None if kind == SOURCE_DROPS else ALL_SHORTCUTS if kind == SOURCE_ALL else path or ALL_SHORTCUTS + "-"
            return list(cached.get(slot, []))
        accept = self._item_filter()  # no cache (plan built synchronously elsewhere): compute here
        items = [i for i in self.session.items if accept(i)]
        found = actions_by_origin(plan, items, self.session.apply_alerts)
        return [a for origin, actions in found.items() if origin != ALL_SHORTCUTS for a in actions]

    def _refresh_pending_ui(self) -> None:
        """Banner (never on the Sizes / Actions pages) and the Actions page."""
        moves = [a for a in self._pending_actions if a.category not in NOT_STRUCTURAL]
        self.change_banners.set_count(len(moves), allowed=self._view not in _PAGE_VIEWS)
        self._refresh_errors()
        if self._view == VIEW_ACTIONS:
            self.actions_view.set_grouping(self.settings.collections.active)
            self.actions_view.set_actions(self._pending_actions)

    def _show_actions(self, category: ActionCategory) -> None:
        self.set_view(VIEW_ACTIONS)
        self.actions_view.show_category(category)

    def review_pending(self) -> None:
        """The folder moves counted by the yellow banner."""
        self._show_actions(next((a.category for a in self._pending_actions if a.category not in NOT_STRUCTURAL),
                                ActionCategory.COLLECTIONS))

    def show_collections(self) -> None:
        """Propose to group the films of the source on screen that belong to the same collection."""
        self._show_actions(ActionCategory.COLLECTIONS)

    def turn_collections_on(self) -> None:
        if self._busy:
            self.statusBar().showMessage("Busy: try again when the task is done.", 6000)
            return
        new = copy.deepcopy(self.settings)
        new.collections.mode = "sequels"
        self.apply_preferences(new)

    def fix_actions(self, actions: list, everything: bool) -> None:
        """Do the given actions now, whatever is checked in the lists (``everything``: a whole tab, asked first)."""
        ids = list(dict.fromkeys(i for a in actions for i in a.item_ids))
        if not ids:
            return
        if actions[0].category is ActionCategory.ALERTS:
            self.fix_errors(ids)
            return
        if everything:
            accepted = self.session.accepted_ids(self._online_filter(), only=ids)
            count = self.session.count_pending(accepted)
            unsure = sum(i.id in accepted and i.status is ItemStatus.REVIEW for i in self.session.items)
            text = f"{_plural(count, 'item')} will be renamed or moved."
            if unsure:
                text += f"\n{_plural(unsure, 'uncertain name')}: look at the “To review” tab first."
            if count and not self._ask(actions[0].category.value, f"{text}\n\nYou can undo it from the ⚙ menu.",
                                       "Fix All"):
                return
        self._start_apply(ids)

    def _errors(self) -> dict[str, str | None]:
        """Items in error of the source on screen (id -> how the app can solve it, None: it cannot)."""
        accept = self._item_filter()
        return {i.id: repair_of(i) for i in self.session.items
                if i.status in ERROR_STATUSES and not i.ignored and accept(i)}

    def _refresh_errors(self) -> None:
        errors = self._errors()
        self.errors_banner.set_errors(len(errors), sum(r is not None for r in errors.values()),
                                      allowed=self._view not in _PAGE_VIEWS)

    def fix_errors(self, only: list[str] | None = None) -> None:
        """Solve the errors the app can solve (new names in the list, folders read again); none: show them.
        ``only``: ids of the items to solve (default: every one of the source on screen)."""
        repairs = {i: r for i, r in self._errors().items() if r is not None and (only is None or i in only)}
        if not repairs:
            self._filter_status("problems")
            return
        if self._busy:
            self.statusBar().showMessage("Busy: click Fix Errors again when the task is done.", 6000)
            return
        stale = {o for o in self._origins_of([i for i, r in repairs.items() if r == REFRESH]) if o is not None}
        if stale:
            self._requeue_verify.append((sorted(stale), True, False))  # runs once the names are done
        if stale and RENAME not in repairs.values() and None not in self._origins_of(list(repairs)):
            self._run_queued_verify()
            return
        self._begin_edit_task("Fixing errors…")
        self.worker.fix_errors(list(repairs))

    def _sync_actions_filter(self) -> None:
        kind, path = self._source
        self.actions_view.set_filter(path if kind == SOURCE_SHORTCUT else None, drops=kind == SOURCE_DROPS)

    def _on_actions_filter(self, path: object) -> None:
        """The filter of the Actions page changed: select that shortcut in the sidebar."""
        self.shortcuts.select_path(path if isinstance(path, str) else None)

    def _reveal_path(self, path: Path) -> None:
        reveal_in_finder(path, window=self)

    def _select_items(self, ids: list[str]) -> None:
        """Select the rows of ``ids`` in the Files list (switching to it) and open their folders."""
        if self._view != VIEW_FILES:
            self.set_view(VIEW_FILES)
        selection = QItemSelection()
        last = self.model.columnCount() - 1
        first_index = None
        for item_id in ids:
            index = self.proxy.mapFromSource(self.model.index_of_id(item_id))
            if not index.isValid():
                continue
            parent = index.parent()
            while parent.isValid():
                self.tree.expand(parent)
                parent = parent.parent()
            selection.select(index, index.siblingAtColumn(last))
            first_index = first_index or index
        if first_index is None:
            return
        self.tree.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect
                                          | QItemSelectionModel.SelectionFlag.Rows)
        self.tree.scrollTo(first_index)

    def _refresh_counts(self) -> None:
        """Title, counters, actions and details (no disk access: safe for a quick repaint of rows)."""
        self._tooltip_cache = None  # the rows changed
        c = self.model.counts(self._source)
        self.setWindowTitle(f"CleanName {__version__} — {_plural(c['total'], 'item')}")
        self._render_counts(c)
        self._refresh_errors()
        self._update_actions()
        self._refresh_details()

    def _render_counts(self, c: dict[str, int] | None = None) -> None:
        """Footer summary (also re-rendered on a theme change)."""
        c = c or self.model.counts(self._source)
        parts = [f"{c['total']} items"] if c["total"] else []
        links = [f"{c[name]} {label}" if c[name] else "" for name, label, _key in _COUNTERS]
        kind, path = self._source
        if kind == SOURCE_SHORTCUT and path:
            parts.insert(0, f"Showing {Path(path).name or path}")
        color = style.current_theme().dim.name()
        self.counts_label.setText(" · ".join(
            [html.escape(p) for p in parts]
            + [f'<a href="{key}" style="color: {color};">{text}</a>'
               for text, (_name, _label, key) in zip(links, _COUNTERS, strict=True) if text]))
        self.counts_label.setAccessibleName(" · ".join(parts + [t for t in links if t]))

    def _filter_status(self, key: str) -> None:
        """A footer counter was activated: show those rows (the Folders list ignores Status)."""
        if not self.status_combo.isEnabled():
            return
        if self._view == VIEW_FOLDERS:
            self.set_view(VIEW_FILES)
        self.status_combo.setCurrentIndex(self.status_combo.findData(key))

    # -- source on screen --------------------------------------------------------------------
    def _item_filter(self):
        """Predicate selecting the items of the source on screen (also used to restrict Apply)."""
        kind, path = self._source
        pins = self.session.drop_pins
        return lambda item: origin_matches(kind, path, item.origin, item.id in pins)

    def _offline_origins(self) -> set[str]:
        return {b for b in self.session.bookmarks if not self._is_available(b)}

    def _filter_without(self, origins: set[str]):
        """:meth:`_item_filter` minus the items that came from ``origins``."""
        shown = self._item_filter()
        return (lambda item: shown(item) and item.origin not in origins) if origins else shown

    def _online_filter(self):
        """Like :meth:`_item_filter`, minus what Apply must not touch: the items of unreachable volumes, and
        those of a shortcut listed from a stale cache (their proposed names come from old settings until
        its background verify ends)."""
        return self._filter_without(self._offline_origins() | self.session.stale_origins)

    def _held_back_count(self, origins: set[str]) -> int:
        """Operations of the checked items of the source on screen that come from ``origins``."""
        if not origins or self.session.plan is None:
            return 0
        everything = self.session.accepted_ids(self._item_filter())
        kept = self.session.accepted_ids(self._filter_without(origins))
        return self.session.count_pending(everything - kept)

    def _memo(self, name: object, compute):
        """``compute()``, kept while the plan and :meth:`_count_key` are unchanged."""
        if self._plan_stale:
            return compute()
        plan, key = self.session.plan, self._count_key()
        cache = self._tooltip_cache
        if cache is None or cache[0] is not plan or cache[1] != key:
            cache = self._tooltip_cache = (plan, key, {})
        if name not in cache[2]:
            cache[2][name] = compute()
        return cache[2][name]

    def _offline_count(self) -> int:
        """Operations of the checked items of the source on screen that sit on offline volumes."""
        return self._memo("offline", lambda: self._held_back_count(self._offline_origins()))

    def _stale_count(self) -> int:
        """Operations held back because their shortcut still waits for its refresh (stale cache)."""
        return self._memo("stale", lambda: self._held_back_count(
            self.session.stale_origins - self._offline_origins()))

    def _available_count(self) -> int:
        """Operations the user could check in the source on screen."""
        accept = self._online_filter()
        return self.session.count_pending({i.id for i in self.session.items if accept(i)})

    def _count_key(self) -> tuple:
        """What the Apply count depends on besides the plan: edits, source, items, stale and offline origins."""
        return (self.session.user_edits.version, self._source, len(self.session.items),
                frozenset(self.session.stale_origins), frozenset(self._offline_origins()))

    def _apply_count(self) -> int | None:
        """Operations Apply would run now: the checked items of the source on screen (None: checking).

        Counted on the cached plan (no disk access): sidecars and folders included, blocked
        operations excluded. Cached until the plan, the selection, the source or the items change.
        """
        if self._plan_stale:
            return None
        plan = self.session.plan
        key = self._count_key()
        cache = self._count_cache
        if cache is not None and cache[0] is plan and cache[1] == key:
            return cache[2]
        count = self.session.count_pending(self._accepted_ids(plan, key))
        self._count_cache = (plan, key, count)
        return count

    def _accepted_ids(self, plan, key: tuple) -> set[str]:
        """Ids Apply would run, cached with the same key as the count (shared with the tooltip)."""
        cache = self._accepted_cache
        if cache is not None and cache[0] is plan and cache[1] == key:
            return cache[2]
        accepted = self.session.accepted_ids(self._online_filter())
        self._accepted_cache = (plan, key, accepted)
        return accepted

    def _filters_active(self) -> bool:
        return bool(self._applied_search.strip()) or "all" != self.type_combo.currentData() \
            or "all" != self.status_combo.currentData()

    def _hidden_count(self, count: int | None) -> int:
        """Operations Apply would run whose row the search / Type / Status filters hide (no disk access)."""
        if not count or not self._filters_active():
            return 0
        filters = (self._applied_search, self.type_combo.currentData(), self.status_combo.currentData())
        return self._memo(("hidden", filters), self._count_hidden)

    def _count_hidden(self) -> int:
        self._apply_source_filters(("files",))  # the files proxy lags behind while Folders is shown
        hidden = set()
        for item_id in self._accepted_ids(self.session.plan, self._count_key()):
            index = self.model.index_of_id(item_id)
            if index.isValid() and not self.proxy.mapFromSource(index).isValid():
                hidden.add(item_id)
        return self.session.count_pending(hidden)

    def _apply_search(self) -> None:
        """Filter the lists with the search text now (end of the debounce, or a programmatic clear)."""
        self._search_timer.stop()
        self._applied_search = self.search.text()
        self.proxy.set_text_filter(self._applied_search)
        self.folder_proxy.set_text_filter(self._applied_search)
        self._on_filters_changed()

    def _on_filters_changed(self) -> None:
        self._sync_central()
        self._update_actions()

    def _clear_filters(self) -> None:
        self.search.clear()
        self._apply_search()
        self.type_combo.setCurrentIndex(0)
        self.status_combo.setCurrentIndex(0)

    def _apply_tooltip(self, count: int | None, hidden: int = 0) -> str:
        """Tooltip of Apply: what the N operations are, e.g. « 2 files · 1 folder »."""
        if self._streaming:
            return "Analysis in progress"
        base = "Rename the checked items now (⌘↩)"
        offline = self._offline_count()
        if offline:
            base += f"\n{offline} item{'s' if offline != 1 else ''} on offline volumes {'are' if offline != 1 else 'is'} not included"
        stale = self._stale_count()
        if stale:
            base += f"\n{stale} item{'s' if stale != 1 else ''} wait{'' if stale != 1 else 's'} for their shortcut to be refreshed"
        if count is None:
            return base + "\nChanges are being checked: the count is not known yet"
        if not count:
            return base
        if hidden:
            base += f"\n{hidden} of them {'is' if hidden == 1 else 'are'} hidden by the current filters"
        files, folders = self._memo("breakdown", lambda: self.session.count_breakdown(
            self._accepted_ids(self.session.plan, self._count_key())))
        parts = [f"{files} file{'s' if files != 1 else ''}"] if files else []
        if folders:
            parts.append(f"{folders} folder{'s' if folders != 1 else ''}")
        return f"{base}\n{' · '.join(parts)}"

    def _apply_filter(self, only: list[str] | None = None):
        """Predicate selecting exactly what Apply runs: checked items of the source on screen (or ``only``)."""
        accepted = self.session.accepted_ids(self._online_filter(), only=only)
        return lambda item: item.id in accepted

    def _dropped_dirs(self) -> list[Path]:
        """Dropped folders; the answer is kept until the next task ends (no disk access on a repaint). On a
        volume, a folder is what the monitor found reachable: asked in the background, left out until then."""
        paths = tuple(self.session.input_paths)
        if self._dropped_cache is None or self._dropped_cache[0] != paths:
            old = self._dropped_cache[0] if self._dropped_cache else ()
            self.volumes.forget([str(p) for p in old if p not in paths and volume_state.on_volume(p)])
            dirs = [p for p in paths if volume_state.ui_is_dir(p, unknown=False)]
            self._dropped_cache = (paths, dirs)
            self.volumes.refresh([str(p) for p in paths if volume_state.on_volume(p) and not self.volumes.is_known(str(p))])
            return list(self._dropped_cache[1] if self._dropped_cache else dirs)
        return list(self._dropped_cache[1])

    def _source_roots(self) -> list[Path] | None:
        """Folders of the source on screen (None for All: every root)."""
        kind, path = self._source
        if kind == SOURCE_SHORTCUT and path:
            return [Path(path)]
        if kind == SOURCE_DROPS:
            return self._dropped_dirs()
        return None

    def _clean_tooltip(self) -> str:
        kind, path = self._source
        what = {SOURCE_SHORTCUT: Path(path).name if path else "", SOURCE_ALL: "all shortcuts",
                SOURCE_DROPS: "dropped folders"}[kind]
        return f"Clean Directory… ({what}) (⇧⌘K)"

    def _sync_central(self) -> None:
        """DropZone (nothing dropped), the lists, a notice (empty source) or the Sizes view."""
        kind, path = self._source
        counts = Counter(i.origin for i in self.session.items) + self._stream_counts
        loaded = self.session.loaded_origins
        unloaded = [b for b in self.session.bookmarks if b not in loaded
                    and (self._is_available(b) or self._has_cache(b))]
        offline = [p for p in self._offline_shortcuts() if counts.get(p)]
        self.offline_bar.setVisible(bool(offline) and self._view not in _PAGE_VIEWS)
        if len(offline) == 1:
            self.offline_bar.label.setText(f"{Path(offline[0]).name or offline[0]} offline — showing cached contents")
        else:
            self.offline_bar.label.setText(f"{len(offline)} shortcuts offline — showing cached contents")
        self.load_bar.setVisible(kind == SOURCE_ALL and bool(unloaded) and self._view not in _PAGE_VIEWS)
        n = len(unloaded)
        self.load_bar.label.setText(f"{n} shortcut{'s' if n != 1 else ''} not loaded yet")
        if self._view == VIEW_SIZES:
            self.central.setCurrentWidget(self.sizes)
            return
        if self._view == VIEW_ACTIONS:
            self.central.setCurrentWidget(self.actions_view)
            return
        if kind == SOURCE_DROPS:
            ids = {i.id for i in self.session.items}
            pinned = any(p in ids for p in self.session.drop_pins)  # a re-listed shortcut item shows here too
            if counts.get(None) or pinned:
                self._show_list()
            else:
                self.central.setCurrentWidget(self.empty_state)
            if self._focus_list_pending and self.central.currentWidget() is self.views:
                self._focus_list_pending = False
                self._focus_active_view()
        elif kind == SOURCE_ALL:
            if any(origin is not None for origin in counts):
                self._show_list()
            elif not self.session.bookmarks:
                self._show_notice("No shortcuts yet", "Add a folder with + in the sidebar.",
                                  "Add Folder…", self.add_shortcut_dialog)
            else:
                self._show_notice("No shortcut loaded yet", "Select a shortcut, or load them all.")
        elif counts.get(path):
            self._show_list()
        else:
            title, subtitle = self._empty_shortcut_text(path or "")
            if title == "Not loaded yet":
                self._show_notice(title, subtitle, "Refresh", lambda: self.verify([path]))
            else:
                self._show_notice(title, subtitle)

    def _show_list(self) -> None:
        """The lists, or « No match » when the search / filters leave the one on screen empty."""
        folders = self._view == VIEW_FOLDERS
        # the folders list ignores Type and Status: only the search can empty it
        filtered = bool(self._applied_search.strip()) if folders else self._filters_active()
        if filtered and not (self.folder_proxy if folders else self.proxy).rowCount():
            self._show_notice("No match", button="Clear filters", action=self._clear_filters)
        else:
            self.central.setCurrentWidget(self.views)

    def _show_notice(self, title: str, subtitle: str = "", button: str = "", action=None) -> None:
        self._notice_action = action or self._clear_filters
        self.notice.set_text(title, subtitle, button)
        self.central.setCurrentWidget(self.notice)

    def _empty_shortcut_text(self, path: str) -> tuple[str, str]:
        record = self.shortcut_state.get(path)
        if not self._is_available(path) or (record is not None and record.missing):
            return "Volume not available", path  # offline and never cached
        if path in self.session.loaded_origins:
            return "This folder has no media", path
        if path in self._loading or path in self._queued_verify:
            return "Loading…", path
        return "Not loaded yet", "Refresh it with ⌘R or the context menu."

    def _on_files_edited(self) -> None:
        self._reset_folders(coalesce=True)
        self._on_model_changed()

    def _reset_folders(self, *, coalesce: bool = False) -> None:
        """Rebuild the folders list only when it is on screen; otherwise when it is shown."""
        if self._view != VIEW_FOLDERS:
            self._folders_dirty = True
        elif coalesce:
            self._folders_dirty = False
            self._coalescer.request(self.folder_model, self.folder_model.reset)
        else:
            self._folders_dirty = False
            self.folder_model.reset()

    # -- background edits (content type, reset names, remove) --------------------------------
    def _begin_edit_task(self, message: str) -> None:
        """Light busy state: no dialog; content types can still be chosen (queued after the task)."""
        self._abandon_plan_check()
        self._task_phase = message.rstrip("…")
        self._set_busy(True)
        self.model.set_pending(True)
        self.cancel_button.setVisible(False)
        self.progress_bar.setRange(0, 0)
        self.progress_label.setText(message)
        self.statusBar().clearMessage()

    def _request_content_type(self, ids: list[str], key: str | None) -> None:
        """Queue a content-type change on the worker; it never blocks and is never refused.

        The row is repainted as soon as the worker has re-analysed the group (``type_applied``).
        The full plan is rebuilt in the background once the changes stop for PLAN_DEBOUNCE_MS;
        until then Apply reads « Checking… ».
        """
        self._invalidate_plan(self._origins_of(ids))
        self.worker.set_content_type(ids, key)

    def open_error_log(self) -> None:
        """Open error.log in Console.app (plain ``open`` when Console cannot be started)."""
        path = error_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        if not QProcess.startDetached("open", ["-a", "Console", str(path)]):
            QProcess.startDetached("open", [str(path)])

    def show_logs_in_finder(self) -> None:
        folder = error_log_path().parent
        folder.mkdir(parents=True, exist_ok=True)
        QProcess.startDetached("open", [str(folder)])

    def _request_name(self, item_id: str, name: str | None) -> None:
        """Queue a manual-name edit: the row already shows it, the worker re-analyses then the plan is rebuilt."""
        self._invalidate_plan(self._origins_of([item_id]))
        self.worker.set_user_name(item_id, name)

    def _origins_of(self, ids: list[str]) -> set[str | None]:
        """Origins (None: drops) of the items ``ids``, in memory."""
        wanted = set(ids)
        return {i.origin for i in self.session.items if i.id in wanted}

    def _invalidate_plan(self, origins: set[str | None] | frozenset | None = None, *,
                         fast: bool = False) -> None:
        """The plan is obsolete: stop whatever checks it, mark Apply as checking, restart the debounce.

        ``origins``: the origins that changed (None = drops); the check probes the disk for the union
        of those pending, the others reuse their plan. ``None`` as argument: everything. ``fast``: a drop
        (or Apply, see :meth:`request_plan_for`) uses PLAN_FAST_DEBOUNCE_MS instead of PLAN_DEBOUNCE_MS.
        """
        if origins is None:
            self._plan_dirty_all = True
        else:
            self._plan_dirty.update(origins)
        self._plan_fast = self._plan_fast or fast
        self._plan_gen += 1
        self.worker.note_change(self._plan_gen)  # a running or queued older plan check stops
        self._plan_stale = True
        self._plan_timer.start(self.PLAN_FAST_DEBOUNCE_MS if self._plan_fast else self.PLAN_DEBOUNCE_MS)
        self._update_actions()

    def request_plan_for(self, origins: set[str | None] | None, *, fast: bool = True) -> None:
        """Hook for a caller that knows which origins to plan (e.g. after Apply): marks them dirty and
        schedules the check with the short debounce."""
        self._invalidate_plan(origins, fast=fast)

    def _abandon_plan_check(self) -> None:
        """A task that rebuilds the plan itself starts: the pending check is void."""
        self._plan_gen += 1
        self.worker.note_change(self._plan_gen)
        self._plan_timer.stop()
        self._plan_stale = False

    def _request_plan_check(self) -> None:
        origins = None if self._plan_dirty_all else frozenset(self._plan_dirty)
        self.worker.refresh_plan_later(self._plan_gen, origins)

    @Slot(object)
    def _on_type_applied(self, result: EditResult) -> None:
        """A content-type change was applied by the worker: repaint the rows (plan check still pending)."""
        current = self._current_item() if self._view == VIEW_FILES else None
        keep = ([i.id for i in self.selected_items()], current.id if current is not None else None)
        structure = self.model.apply_edit_result(result.ids, result.rows)
        self._reset_folders(coalesce=True)
        if structure:
            self._keep_selection = keep
            self._coalescer.request(self, self._finish_edit_view)  # after the model reset
        else:
            self._refresh_counts()

    def _sync_badges(self) -> None:
        """Recount the groups to rename of the loaded shortcuts (an ignored item no longer counts)."""
        changed = False
        for origin in self.session.loaded_origins:
            record = self.shortcut_state.get(origin)
            if record is None or record.missing:
                continue
            count, pending = self.session.origin_counts(origin)
            if (record.to_rename, record.pending) != (count, pending):
                record.to_rename, record.pending = count, pending
                changed = True
        if changed:
            self._save_shortcut_state()
            self._refresh_shortcuts()

    @Slot(int)
    def _on_plan_ready(self, generation: int) -> None:
        """The full plan of ``generation`` is known: conflicts and the Apply count are exact again."""
        if generation != self._plan_gen:
            return
        self._plan_stale = False
        self._plan_dirty.clear()
        self._plan_dirty_all = self._plan_fast = False
        if self._drop_t0 is not None:
            log.info("drop: ready in %d ms", (time.perf_counter() - self._drop_t0) * 1000)
            self._drop_t0 = None
        self.model.refresh_all()
        self._reset_folders(coalesce=True)
        self._refresh_counts()
        self._sync_badges()
        self._update_structural()

    @Slot(object)
    def _on_edit_finished(self, result: EditResult) -> None:
        current = self._current_item() if self._view == VIEW_FILES else None
        keep = ([i.id for i in self.selected_items()], current.id if current is not None else None)
        self._set_busy(False)
        self._apply_queued_checks()  # before anything queued (Apply, a drop) can start
        QTimer.singleShot(0, self._run_queued_verify)
        self.model.set_pending(False)
        structure = self.model.apply_edit_result(result.ids, result.rows)
        self._reset_folders(coalesce=True)
        if result.kind == EDIT_FIX and result.changed:
            keep = (result.changed, result.changed[0])  # shows what was renamed
            self.statusBar().showMessage(
                f"{_plural(len(result.changed), 'new name')} proposed on the highlighted rows: tick the ones you want, then click Apply")
        if structure:
            self._keep_selection = keep
            self._coalescer.request(self, self._finish_edit_view)  # after the model reset
        else:
            if result.kind == EDIT_FIX:
                self._restore_selection(*keep)
            self._on_model_changed()
        self._sync_badges()
        self._owed_plan_check()

    def _finish_edit_view(self) -> None:
        keep, self._keep_selection = self._keep_selection, None
        if keep is not None and self._view == VIEW_FILES:
            self._restore_selection(*keep)
        self._on_model_changed()

    def _restore_selection(self, ids: list[str], current: str | None) -> None:
        """Select again the rows that survived a rebuild of the tree."""
        selection = QItemSelection()
        last = self.model.columnCount() - 1
        for item_id in ids:
            source = self.model.index_of_id(item_id)
            if not source.isValid():
                continue
            first = self.proxy.mapFromSource(source)
            if first.isValid():
                selection.select(first, first.siblingAtColumn(last))
        model = self.tree.selectionModel()
        model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect
                     | QItemSelectionModel.SelectionFlag.Rows)
        if current is not None:
            index = self.proxy.mapFromSource(self.model.index_of_id(current))
            if index.isValid():
                model.setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)

    # -- selection (check boxes) ---------------------------------------------------------------
    def _on_checks_changed(self) -> None:
        self.model.refresh_checks()
        self.folder_model.refresh_checks()
        self._schedule_header_sync()
        self._update_actions()

    def _schedule_header_sync(self) -> None:
        if self._busy:  # walking the proxy while a worker holds the GIL freezes the UI; redone at task end
            return
        self._coalescer.request(self.tree.check_header, self._sync_header_checks)

    def _visible_items(self) -> list[MediaItem]:
        """Items of the rows the active list shows (children of expanded or collapsed rows included)."""
        out: list[MediaItem] = []

        def walk(parent: QModelIndex) -> None:
            for row in range(self.proxy.rowCount(parent)):
                index = self.proxy.index(row, 0, parent)
                item = self.model.node_item(self.proxy.mapToSource(index))
                if item is not None:
                    out.append(item)
                walk(index)

        self._apply_source_filters(("files",))  # callers want the list of the current source
        walk(QModelIndex())
        return out

    def _visible_folder_rows(self):
        self._apply_source_filters(("folders",))
        return [self.folder_model.row_at(self.folder_proxy.mapToSource(self.folder_proxy.index(r, 0)).row())
                for r in range(self.folder_proxy.rowCount())]

    def _sync_header_checks(self) -> None:
        """State of the header check boxes: all / some / none of the visible rows checked."""
        if self._view == VIEW_FOLDERS:  # the hidden list is not filtered nor counted
            self.folder_view.check_header.set_check_state(
                self.folder_model.check_state_of_rows(self._visible_folder_rows()))
        else:
            self.tree.check_header.set_check_state(
                self.model.check_state_of_items(self._visible_items(), include_children=False))

    def _queue_checks(self, paths: list[Path], value: bool, linked: bool) -> None:
        """A check toggled while a task runs: queued by source path (see ``_apply_queued_checks``)."""
        self._check_queue.append(("paths", list(paths), value, linked))

    def _apply_queued_checks(self) -> None:
        """End of a task (UI thread): give the queued toggles to the session, in order, and drop the overlay."""
        queue, self._check_queue = self._check_queue, []
        self._check_overlay.clear()
        if not queue:
            return
        session = self.session
        by_path = {i.source: i for i in session.items}
        for entry in queue:
            if entry[0] == "all":
                session.check_all(entry[1], entry[2])
                continue
            _, paths, value, linked = entry
            items = [by_path[p] for p in paths if p in by_path]  # removed items are skipped
            if linked:
                items = session.linked_to(items)
            if items:
                session.set_checked(items, value)
        self._on_checks_changed()

    def toggle_visible_checks(self) -> None:
        """Header check box: check everything visible, or uncheck it when it is all checked."""
        if self._busy and self._executing:
            return
        if self._view == VIEW_FOLDERS:
            rows = self._visible_folder_rows()
            state = self.folder_model.check_state_of_rows(rows)
            if state is not None:
                self.folder_model.set_rows_checked(rows, state is not Qt.CheckState.Checked)
        elif self._view == VIEW_FILES:
            items = self._visible_items()
            state = self.model.check_state_of_items(items, include_children=False)
            if state is not None:
                self.model.set_items_checked(items, state is not Qt.CheckState.Checked,
                                             include_children=False)

    def toggle_selected_checks(self) -> None:
        """Space: check the selected rows, or uncheck them when they are all checked."""
        if self._busy and self._executing:
            return
        if self._view == VIEW_FOLDERS:
            rows = [self.folder_model.row_at(self.folder_proxy.mapToSource(i).row())
                    for i in self.folder_view.selectionModel().selectedRows(0)]
            state = self.folder_model.check_state_of_rows(rows)
            if state is not None:
                self.folder_model.set_rows_checked(rows, state is not Qt.CheckState.Checked)
        elif self._view == VIEW_FILES:
            items = self.selected_items()
            state = self.model.check_state_of_items(items)
            if state is not None:
                self.model.set_items_checked(items, state is not Qt.CheckState.Checked)

    def set_source_checked(self, value: bool) -> None:
        """Check All / Uncheck All: every item of the source on screen."""
        if self._busy and self._executing:
            return
        if self._busy:  # shown now, given to the session when the task ends
            ok = self._item_filter()
            shown = [*self.model._items.values(),
                     *(r.item for r in self.folder_model._rows if r.item is not None)]
            self._check_overlay.update({i.source: value for i in shown if ok(i)})
            self._check_queue.append(("all", value, ok))
        else:
            self.session.check_all(value, self._item_filter())
        self._on_checks_changed()

    def _on_folders_edited(self) -> None:
        self.model.refresh_all()
        self._on_model_changed()

    def _refresh_details(self) -> None:
        if not hasattr(self, "dock") or not self.dock.isVisibleTo(self):
            return
        selected = self.selected_items()
        item = self._current_item() if selected else None
        self.details.show_item(item, self.session.linked(item) if item else [], len(selected))

    # -- views -------------------------------------------------------------------------------
    def _sync_view_widgets(self, *, sync_central: bool = True) -> None:
        index = VIEWS.index(self._view)
        self.view_actions[self._view].setChecked(True)
        self.segmented.set_current(index)
        sizes_ok = self._source[0] != SOURCE_DROPS  # Sizes needs a shortcut (or All)
        sizes_button = self.segmented.buttons[VIEWS.index(VIEW_SIZES)]
        sizes_button.setEnabled(sizes_ok)
        sizes_button.setToolTip(f"{_VIEW_LABELS[VIEW_SIZES]} ({self.view_actions[VIEW_SIZES].shortcut().toString()})"
                                if sizes_ok else SIZES_DISABLED_TIP)
        self.view_actions[VIEW_SIZES].setEnabled(sizes_ok)
        if self._view in _LIST_VIEWS:
            self.views.setCurrentIndex(index)
        page = self._view in _PAGE_VIEWS
        for widget in (self.type_combo, self.status_combo, self.search):
            widget.setEnabled(not page)  # they filter the lists, not the chart / the actions
        self.act_find.setEnabled(not page)
        self._filter_menu.setEnabled(not page)
        if self._view == VIEW_ACTIONS:
            self._sync_actions_filter()
        if sync_central:
            self._sync_central()
        self.sizes.set_active(self._view == VIEW_SIZES)
        self._update_structural()  # banner hidden on the pages, shown again on the lists

    def set_view(self, view: str) -> None:
        """Switch between the files tree, the folders list and the sizes chart (not Sizes on Drop)."""
        if view not in VIEWS or (view == VIEW_SIZES and self._source[0] == SOURCE_DROPS):
            self.view_actions[self._view].setChecked(True)
            return
        self._view = self._preferred_view = view
        self._state["view"] = view
        self._apply_source_filters()
        if view == VIEW_FOLDERS and self._folders_dirty:
            self._reset_folders()
        self._sync_view_widgets()
        self._on_selection_changed()

    # -- shortcuts (bookmarks) ---------------------------------------------------------------
    def _refresh_shortcuts(self, *, check: bool = True) -> None:
        paths = self.session.bookmarks
        if check:  # asked in the background; the answer comes back through availability_changed
            self._in_refresh = True
            try:
                self.volumes.check(list(paths))
            finally:
                self._in_refresh = False
        records = {p: self.shortcut_state.get(p) for p in paths}
        missing = {p for p in paths if not self._is_available(p)}
        healed = [r for p, r in records.items() if r is not None and r.missing and p not in missing]
        for record in healed:  # reachable again: the "missing" flag of a verification does not stick
            record.missing = False
        if healed:
            self._save_shortcut_state()
        badges = {p: r.to_rename for p, r in records.items() if r is not None and not r.missing}
        tooltips = {p: shortcut_tooltip(p, r) for p, r in records.items() if r is not None}
        self.shortcuts.set_bookmarks(paths, badges, missing, tooltips, self._magic_folders())
        self.actions_view.set_shortcuts(paths)
        self.sizes.refresh()  # no-op while another view is shown (reloaded when Sizes is opened)
        self._update_actions()

    def _save_shortcut_state(self) -> None:
        try:
            save_shortcut_state(self.shortcut_state, self._shortcut_state_file)
        except OSError as exc:
            log.warning("Could not save the shortcut results: %s", exc)

    def toggle_shortcuts(self) -> None:
        self.shortcuts.setVisible(not self.shortcuts.isVisibleTo(self))
        self._sync_sidebar_action()

    def _sync_sidebar_action(self) -> None:
        visible = self.shortcuts.isVisibleTo(self)
        if visible and self.isVisible():
            visible = self.splitter.sizes()[0] > 0  # dragged shut counts as hidden
        self.act_shortcuts.setChecked(visible)
        self.act_toggle_sidebar.setText("Hide Shortcuts" if visible else "Show Shortcuts")
        if visible:  # the menu and the search stay reachable without the sidebar
            self.shortcuts.hold_tools(self.header.tools)
        elif self.header.tools.parent() is not self.header:
            self.header.take_tools()
        self.header.tools.show()  # hidden by Qt when it changes parent

    def _on_source_selected(self, source: object) -> None:
        """A click in the sidebar: Drop Files or Folders, All shortcuts or one shortcut.

        The lists are filtered on that source; a shortcut not loaded yet is verified at once.
        """
        kind, path = source  # type: ignore[misc]
        self._source = (kind, path)
        self._state["selected_source"] = [kind, path]
        self._state["selected_shortcut"] = path if kind == SOURCE_SHORTCUT else None
        self.sizes.set_target(path if kind == SOURCE_SHORTCUT else None)
        self._view = self._preferred_view if kind != SOURCE_DROPS or self._preferred_view != VIEW_SIZES else VIEW_FILES
        self._apply_source_filters()  # the visible list only; the other one when it is shown
        if self._view == VIEW_FOLDERS and self._folders_dirty:
            self._reset_folders()
        self._sync_view_widgets()  # the page switches at once (cheap: no disk access)
        if kind == SOURCE_SHORTCUT and path:
            self._autoload(path)
        if not self._source_task_pending:  # counts, banners, Apply and details: once per turn
            self._source_task_pending = True
            QTimer.singleShot(0, self._finish_source_change)

    def _finish_source_change(self) -> None:
        self._source_task_pending = False
        if not self._closed:
            self._refresh_counts()
            self._update_structural()

    def _apply_source_filters(self, ensure: tuple[str, ...] = ()) -> None:
        """Filter the proxy on screen by the current source; the other one stays out of date until shown."""
        folders_shown = self._view == VIEW_FOLDERS
        for name, proxy, shown in (("files", self.proxy, not folders_shown),
                                   ("folders", self.folder_proxy, folders_shown)):
            if (shown or name in ensure) and self._proxy_source[name] != self._source:
                self._proxy_source[name] = self._source
                proxy.set_source_filter(*self._source)

    def _load_cache_at_launch(self) -> None:
        """List the cached content of the shortcuts at once (no parsing); the index then updates it."""
        todo = [b for b in self.session.bookmarks if self.session.has_cache(b, allow_stale=True)]  # offline too
        self._cached_at_launch = set(todo)
        if todo:
            self._launch_load = True
            self._begin_task("Loading")  # only the SQLite read and the JSON decode
            self.worker.load_cache(todo, allow_stale=True)
        if self.session.bookmarks:  # never wipe the cache because the shortcut list came back empty
            self.worker.prune_cache(list(self.session.bookmarks))  # queued after the load: once per launch

    def _request_added_backfill(self) -> None:
        """Ask the worker for the creation date of cached files that lack it, once per shortcut whose volume
        the monitor says is reachable (never a disk call here)."""
        if self._closed:
            return
        ready = [o for o in sorted(self.session.added_missing) if o in self.session.bookmarks
                 and o not in self._backfill_sent
                 and (not volume_state.on_volume(o) or self.volumes.is_known(o)) and self._is_available(o)]
        if ready:
            self._backfill_sent.update(ready)
            self.worker.backfill_added(ready)

    @Slot(object)
    def _on_added_filled(self, done: list[str]) -> None:
        """The creation dates were read: repaint the Date Added column (folder rows included)."""
        if not self._closed:
            self.model.refresh_added()

    @Slot(object)
    def _on_cache_loaded(self, loaded: list[str]) -> None:
        # The cache is trusted as is: only the startup check (if enabled), the refresh icon,
        # Verify All and Apply compare with the disk. A cache written under other settings is shown as it
        # is and verified in the background once its volume is known to be reachable.
        self._launch_load = False
        stale = self.session.stale_origins
        self._stale_pending.update(p for p in loaded if p in stale)
        self._request_added_backfill()

    @Slot(str, object)
    def _on_cache_diff(self, shortcut: str, diff: object) -> None:
        """The index found changes since the cache: analyse only those (queued while a task runs)."""
        if self._closed or shortcut not in self.session.bookmarks:
            return
        self._queued_deltas = [d for d in self._queued_deltas if d[0] != shortcut]
        self._queued_deltas.append((shortcut, diff))
        QTimer.singleShot(0, self._run_queued_verify)

    @Slot(object)
    def _on_delta_applied(self, done: list[str]) -> None:
        if done:
            self._sync_badges()

    def _autoload(self, path: str) -> None:
        """Verify a shortcut the first time it is selected (queued while a task runs); a cached
        shortcut is listed from its cache instead."""
        if (path in self.session.loaded_origins or path in self._loading or path in self._queued_verify
                or path not in self.session.bookmarks
                or (self._launch_load and path in self._cached_at_launch)):  # listed by the launch load
            return
        cached = self._has_cache(path)
        if not cached and not self._is_available(path):
            return  # nothing to list, nothing to scan: the notice says the volume is offline
        if self._busy:
            self._queued_verify.append(path)
        elif cached:  # cache only: the disk is compared with it at Apply (or by an explicit Verify)
            self._queued_verify.append(path)
            self._run_queued_verify()
        else:
            self.verify([path], auto=True)

    def load_all_shortcuts(self) -> None:
        """Verify the shortcuts whose content is not in the session yet (the All view never does it alone)."""
        todo = [b for b in self.session.bookmarks if b not in self.session.loaded_origins
                and (self._is_available(b) or self._has_cache(b))]
        if todo:
            self.verify(todo)

    def clean_current_source(self) -> CleanupDialog | None:
        """Clean Directory for the source on screen: a shortcut, every root (All) or the dropped folders."""
        return self.clean_directory(self._source_roots() or None)

    def add_shortcut_dialog(self) -> None:
        def chosen(folders: list[Path]) -> None:
            if folders:
                self._remember_dir(folders[0])
                self.add_and_scan_shortcuts(folders)

        folder_picker.pick_folders(self, self._last_dir(), chosen)

    def add_magic_folder_dialog(self) -> None:
        def chosen(folders: list[Path]) -> None:
            if folders:
                self._remember_dir(folders[0])
                self.add_magic_folders(folders)

        folder_picker.pick_folders(self, self._last_dir(), chosen)

    def add_magic_folders(self, folders: list[Path]) -> None:
        """Explain what a magic folder does, then watch these folders and list them as shortcuts."""
        names = ", ".join(f"“{Path(f).name or f}”" for f in folders)
        if not self._ask("Add Magic Folder", MAGIC_TEXT.format(
                names=names, grouping=MAGIC_GROUPING if self.settings.collections.active else ""), "Add Magic Folder"):
            return
        paths = [str(Path(f).expanduser().absolute()) for f in folders]
        known = {_watched_path(f): f for f in self.settings.watch.folders
                 if isinstance(f, dict) and f.get("type") in SUPPORTED_TYPES}
        new = {"type": "auto", "collections": self.settings.collections.mode}
        others = [f for f in self.settings.watch.folders if _watched_path(f) not in paths]
        self._watched_folders_dialog().save_folders(
            [*others, *({**known.get(p, new), "path": p, "enabled": True} for p in paths)],
            then=lambda: self.add_and_scan_shortcuts(folders))

    def _magic_folders(self) -> set[str]:
        """Paths of the folders organised automatically."""
        return {_watched_path(f) for f in self.settings.watch.folders
                if isinstance(f, dict) and f.get("enabled", True) and f.get("type") in SUPPORTED_TYPES}

    @Slot(str)
    def _on_watcher_moved(self, path: str) -> None:
        self._moved_in.update(b for b in self.session.bookmarks if Path(path).is_relative_to(b))
        self._moved_timer.start()

    def _refresh_moved(self) -> None:
        paths, self._moved_in = sorted(self._moved_in), set()
        if paths and not self._closed:
            self._requeue_verify.append((paths, True, False))  # now, or once the running task ends
            self._run_queued_verify()

    def add_shortcuts(self, folders: list[Path]) -> list[str]:
        """Save folders as shortcuts (persisted in the settings); returns the ones that are new."""
        added = []
        for folder in folders:
            if volume_state.ui_is_dir(folder):  # on a volume: the monitor's answer, never a stat
                key = str(Path(folder).expanduser().absolute())
                if key not in self.session.bookmarks:
                    added.append(key)
                self.session.add_bookmark(folder)
        self._refresh_shortcuts()
        return added

    def add_and_scan_shortcuts(self, folders: list[Path]) -> None:
        """Add folders, select the first one, scan the new ones (queued while busy) and index them."""
        new = self.add_shortcuts(folders)
        first = next((str(Path(f).expanduser().absolute()) for f in folders if volume_state.ui_is_dir(f)), None)
        self._queued_verify.extend(p for p in new if p not in self._queued_verify)
        if first is not None:
            self.shortcuts.select_path(first)  # a new shortcut is already queued: no second verification
        if not new:
            return
        self._run_queued_verify()
        self.reindex_shortcuts(new)

    def _run_queued_verify(self) -> None:
        """Start the verification of the shortcuts added during a task (retried at each task end)."""
        if self._busy or self._closed:
            return
        if self._queued_drops:  # drops first: what the user just did
            paths, allow, origins = self._queued_drops.pop(0)
            self.add_paths(paths, allow_exceed=allow, origins=origins)
            return
        if self._apply_after_preempt:  # Apply clicked during a verification: it runs before the verify restarts
            self._apply_after_preempt = False
            self._start_apply(self._apply_only)
            if self._busy:
                return
        if self._requeue_verify:  # a verification cancelled by a drop / Apply restarts, same arguments
            bookmarks, background, auto = self._requeue_verify.pop(0)
            if bookmarks is not None:
                bookmarks = [b for b in bookmarks if b in self.session.bookmarks]
            if bookmarks is None or bookmarks:
                self.verify(bookmarks, background=background, auto=auto)
                self._goto_all_after_verify = False  # a restart never moves the view the user went to
                if self._busy:
                    return
        if not self._queued_verify:
            if self._queued_deltas:
                deltas, self._queued_deltas = self._queued_deltas, []
                self._begin_task("Updating")
                self._preemptible = ("deltas", list(deltas))
                self.worker.apply_deltas(deltas)
            else:
                self._start_stale_verify()
            return
        paths, self._queued_verify = self._queued_verify, []
        paths = [p for p in paths if p in self.session.bookmarks and p not in self.session.loaded_origins]
        cached = [p for p in paths if self.session.has_cache(p, allow_stale=True)]
        if cached:
            self._queued_verify = [p for p in paths if p not in cached]
            self._begin_task("Loading")
            self.worker.load_cache(cached)
        elif paths:
            self.verify(paths)

    def _start_stale_verify(self) -> bool:
        """Verify, in the background and without any modal sheet, the shortcuts listed from a stale cache.

        Only the ones whose volume is known to be reachable (the monitor's cached answer; never a disk
        call here): an unreachable one stays as listed, an unknown one waits for the monitor's answer.
        """
        ready: list[str] = []
        for path in sorted(self._stale_pending):
            if path not in self.session.bookmarks or path not in self.session.stale_origins:
                self._stale_pending.discard(path)  # removed, or already verified
            elif (not volume_state.on_volume(path) or self.volumes.is_known(path)) and self._is_available(path):
                ready.append(path)
        if not ready:
            return False
        self._stale_pending.difference_update(ready)
        self.verify(ready, background=True)
        if self._busy:
            self._preemptible = ("verify", list(ready))
            self._update_actions()
        return True

    def reveal_shortcut(self, path: str) -> None:
        reveal_in_finder(path, window=self)

    def remove_shortcuts(self, paths: list[str]) -> None:
        gone = self._magic_folders() & {str(Path(p).expanduser().absolute()) for p in paths}
        if gone:  # a folder that left the list must not go on being renamed
            self._set_watched_folders([f for f in self.settings.watch.folders if _watched_path(f) not in gone])
        for path in paths:
            key = str(Path(path).expanduser().absolute())
            self.session.remove_bookmark(path)
            if not self._busy:  # its items leave the list with it
                self.session.remove_origin(key)
            self.shortcut_state.remove(key)
        self._save_shortcut_state()
        if not self._busy:
            self.model.reset()
            self._reset_folders()
        self._refresh_shortcuts()
        self._on_model_changed()

    def verify(self, bookmarks: list[str] | None = None, *, background: bool = False,
               auto: bool = False) -> None:
        """Scan every shortcut (or only ``bookmarks``) and list its content, what must be renamed first.

        Progress, phase and Cancel are in the footer (no modal sheet); the summary goes to the status
        bar. ``background``: not started by the user (stale cache, startup). ``auto``: started by the
        selection of a shortcut.
        """
        if self._busy or not self.session.bookmarks:
            return
        self._loading = set(self.session.bookmarks if bookmarks is None else bookmarks)
        self._silent_verify = auto
        # Verify All from the drops would show nothing new: go to All shortcuts when it is done
        self._goto_all_after_verify = not (auto or background) and self._source[0] == SOURCE_DROPS
        self._pending_message = ""
        self._verify_result = None
        self._begin_task("Refreshing")
        self._preemptible = ("uverify", (None if bookmarks is None else list(bookmarks), background, auto))
        self._update_actions()  # Apply stays available while it runs
        self.worker.verify(bookmarks)

    @functools.cached_property
    def updater(self) -> Updater:
        return Updater(self)

    def run_startup_update_check(self) -> None:
        if not self._closed:
            self.updater.check_at_startup(self._state)

    def run_startup_verify(self) -> bool:
        """Quietly look for new items in the shortcuts (index walk, UI stays free) if the setting is on."""
        if (self._closed or self._startup_check or not self.settings.verify_shortcuts_on_startup
                or not self.session.bookmarks):
            return False
        self._startup_check = True
        self.banner.dismiss()
        self._findings = None
        self.statusBar().showMessage("Checking shortcuts…")
        unknown = [b for b in self.session.bookmarks if not self.volumes.is_known(b)]
        if unknown:  # never walk a mount whose state is not known yet (a dead SMB mount stalls for minutes)
            self._startup_waiting = set(unknown)
            self.volumes.check(unknown)
            if self._startup_waiting:
                return True  # continues in _on_availability_known
        self._start_startup_index()
        return True

    def _start_startup_index(self) -> None:
        """Index the shortcuts reported reachable; the unreachable ones are skipped (their cache stays)."""
        targets = [b for b in self.session.bookmarks
                   if self._is_available(b) or volumes.volume_root(b) is None]  # a local path fails fast
        if not targets:
            self._startup_check = False
            self.statusBar().showMessage("", 1)
            return
        self.reindex_shortcuts(targets)

    @Slot(str, int, str)
    def _on_index_progress(self, shortcut: str, count: int, _path: str) -> None:
        if self._startup_check and not self._closed:
            self.statusBar().showMessage(f"Checking shortcuts… {Path(shortcut).name or shortcut} ({count} items)")

    @Slot(object)
    def _on_startup_index_done(self, results: list[IndexResult]) -> None:
        if not self._startup_check or self._closed:
            return
        self._startup_check = False
        found = collect_findings(results, self.settings.extensions.video + self.settings.extensions.subtitle)
        names = lambda paths: ", ".join(Path(p).name or p for p in paths)  # noqa: E731
        missing = [f"skipped (not found): {names(found.missing)}"] if found.missing else []
        if found.count:
            self._findings = found
            self.banner.show_findings(banner_text(
                len(found.folders), len(found.files), [Path(p).name or p for p in found.shortcuts]))
            self.statusBar().showMessage(" · ".join(["Shortcuts checked", *missing]) if missing else "", 10000)
            return
        only_baseline = bool(found.baselined) and len(found.baselined) == len(results) - len(found.missing)
        parts = ["Shortcuts checked: index created" if only_baseline else NOTHING_NEW_TEXT]
        if found.baselined and not only_baseline:
            parts.append(f"index created for {names(found.baselined)}")
        self.statusBar().showMessage(" · ".join(parts + missing), 10000)

    def dismiss_banner(self) -> None:
        """Close the banner: the index already holds these items, they will not be announced again."""
        self._findings = None
        self.banner.dismiss()

    def show_new_items_details(self) -> None:
        if self._findings is None:
            return
        dialog = NewItemsDialog(self._findings.by_shortcut(), self, details_only=True)
        dialog.exec()
        dialog.deleteLater()

    def review_new_items(self) -> None:
        """Load the announced folders and files through the usual scan (Apply stays manual)."""
        found = self._findings
        if found is None or not found.count:
            return
        if self._busy:
            self.statusBar().showMessage("Busy: click Review & Rename again when the task is done.", 6000)
            return
        self._findings = None
        self.banner.dismiss()
        self._review_pending = True
        origins = {p: s for p in found.paths for s in found.shortcuts if p.is_relative_to(Path(s))}
        self.add_paths(found.paths, origins=origins)

    @Slot(object)
    def _on_verify_finished(self, result: VerifyResult) -> None:
        self._verify_result = result
        for path, record in result.records.items():
            old = self.shortcut_state.get(path)
            if old is not None:  # what the volume monitor learned is not a verification result
                record.mount_url, record.dev = old.mount_url, old.dev
            self.shortcut_state.set(path, record)
        self._save_shortcut_state()
        self._pending_message = self._verify_summary(result)
        self._refresh_shortcuts()

    @staticmethod
    def _verify_summary(result: VerifyResult) -> str:
        text = (f"Refreshed {_plural(result.folders, 'shortcut')} · "
                f"{_plural(result.files_scanned, 'file')} scanned · "
                f"{sum(result.to_rename.values())} to rename · {result.compliant} already compliant")
        skipped = len(result.skipped) + len(result.missing)
        return text + f" · {skipped} skipped"

    # -- adding / analysing ------------------------------------------------------------------
    def add_files_dialog(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(self, "Add Files", self._last_dir())
        if names:
            self._remember_dir(Path(names[0]).parent)
            self.add_paths([Path(n) for n in names])

    def add_folder_dialog(self) -> None:
        def chosen(folders: list[Path]) -> None:
            if folders:
                self._remember_dir(folders[0])
                self.add_paths(folders)

        folder_picker.pick_folders(self, self._last_dir(), chosen)

    def choose_paths_dialog(self) -> None:
        """« Select a file » link: native chooser for files and folders; the choice is a drop."""
        if self._picking_paths:
            return
        self._picking_paths = True

        def chosen(paths: list[Path]) -> None:
            self._picking_paths = False
            if paths:
                self._remember_dir(paths[0].parent)  # no disk access: the parent is enough to start from
                self.add_paths(paths)

        folder_picker.pick_paths(self, self._last_dir(), chosen)

    def _focus_active_view(self) -> None:
        view = self.active_view
        if view is not None and not self.search.hasFocus() and QApplication.activeModalWidget() is None:
            view.setFocus(Qt.FocusReason.OtherFocusReason)

    def select_all_rows(self) -> None:
        """Ctrl+A: the text field that has the focus keeps it; otherwise every row of the list on screen."""
        focus = QApplication.focusWidget() or self.focusWidget()
        if focus is not None and hasattr(focus, "selectAll") and not isinstance(focus, ItemTreeView):
            focus.selectAll()
            return
        view = self.active_view
        if view is not None and not view.is_editing():
            view.selectAll()

    def clear_drops(self) -> None:
        """Clear button: empty the Drops list (the worker removes the dropped items and unpins the others)."""
        if self._busy or self._source[0] != SOURCE_DROPS:
            return
        self._begin_edit_task("Clearing…")
        self.worker.clear_drops()

    def _update_clear_button(self) -> None:
        """Visible on Drops when something is listed there; enabled unless a task runs."""
        if not hasattr(self, "clear_button"):
            return
        listed = False
        if self._source[0] == SOURCE_DROPS:
            ids = {i.id for i in self.session.items}
            listed = (bool(self._stream_counts.get(None)) or any(i.origin is None for i in self.session.items)
                      or any(p in ids for p in self.session.drop_pins))
        self.clear_button.setVisible(listed)
        self.clear_button.setEnabled(not self._busy)

    def add_paths(self, paths: list[Path], *, allow_exceed: bool = False,
                  origins: dict[Path, str] | None = None) -> None:
        """Scan then analyse ``paths`` in the background (queued while a task runs).

        They are drops (listed under Drop Files or Folders) unless ``origins`` says which shortcut
        a path was found in; ``origins`` is None for a drop, which also selects that source.
        """
        if not paths:
            return
        if origins is None and self._drop_queued_t0 is None:
            self._drop_queued_t0 = time.perf_counter()
        if origins is None:
            self._focus_list_pending = True  # the list takes the keyboard focus once it is on screen
        if origins is None:  # a drop shows its rows at once: Drops source, Files list (Folders can stay empty)
            if self._source != (SOURCE_DROPS, None):
                self.shortcuts.select_source((SOURCE_DROPS, None))
            if self._view == VIEW_FOLDERS:
                self.set_view(VIEW_FILES)
                self.view_actions[VIEW_FILES].setChecked(True)
        if self._busy:  # started when the running task ends, before the queued verifications
            entry = (list(paths), allow_exceed, dict(origins) if origins else None)
            if self._preemptible is not None and origins is None and not self._preempted:
                # automatic background work: the drop goes first, the work restarts after it
                self._preempted = True
                self._queued_drops.insert(0, entry)
                self.worker.cancel()
                if origins is None:
                    log.info("drop: %d path(s) received — queued behind %s (pausing it)", len(paths), self._task_phase)
                    self._show_waiting_drop(len(paths))
                return
            self._queued_drops.append(entry)
            if origins is None:
                log.info("drop: %d path(s) received — queued behind %s", len(paths), self._task_phase)
                self._show_waiting_drop(len(paths))
            else:
                self.statusBar().showMessage("Busy: the added items are processed when the current task ends.", 6000)
            return
        if origins is None:
            log.info("drop: %d path(s) received — started", len(paths))
        self._clear_waiting_drop()
        self._silent_verify = False
        self._current_paths = list(paths)
        self._current_origins = origins
        self._allow_exceed = allow_exceed
        self._pending_message = ""
        self._scan_result = None
        self._verify_result = None
        t0, self._drop_queued_t0 = self._drop_queued_t0, None
        self._begin_task("Scanning")
        if origins is None:
            self._drop_task, self._drop_t0, self._drop_first_logged = True, t0, False
        self.worker.add_paths(self._current_paths, allow_exceed, origins)

    def _log_drop_done(self, cancelled: bool, plan_stale: bool) -> None:
        """End of a drop task: one line, and ``_drop_t0`` only survives when a plan check follows."""
        t0 = self._drop_t0
        result = self._scan_result
        ms = (time.perf_counter() - t0) * 1000 if t0 is not None else 0
        if cancelled:
            log.info("drop: cancelled after %d ms", ms)
        elif result is not None:
            pinned = len(result.pinned_ids)
            log.info("drop: done in %d ms — %d added, %d already listed (%d shown in Drops), %d skipped",
                     ms, len(result.items), len(result.duplicates), pinned, len(result.skipped))
            for entry in result.skipped[:5]:
                log.info("drop: skipped %s — %s", entry.path, entry.reason)
        if cancelled or not plan_stale:
            self._drop_t0 = None  # no plan check follows: "drop: ready" would be about something else

    def _show_waiting_drop(self, count: int) -> None:
        """A drop is queued behind the running task: say so on the DropZone and in the status bar."""
        self._waiting_drops += count
        n = self._waiting_drops
        what = f"{n} dropped item{'s' if n != 1 else ''} waiting — {self._task_phase}…"
        self.empty_state.set_pending(what)
        self.statusBar().showMessage(what)  # no timeout: it stays until the drop starts

    def _clear_waiting_drop(self) -> None:
        if self._waiting_drops or self.empty_state.pending_text() is not None:
            self._waiting_drops = 0
            self.empty_state.set_pending(None)

    def reanalyze(self) -> None:
        if self._busy or not self.session.items:
            return
        self._begin_task("Analyzing")
        self.worker.reanalyze()

    def look_up_online(self) -> None:
        if self._busy or not self.session.items:
            return
        self._begin_task("Looking up online")
        self.worker.look_up_online()

    def _on_lookup_finished(self, report: object) -> None:
        self._pending_message = report.summary()
        if report.message:
            self._show_error(report.message)

    def reanalyze_selected(self) -> None:
        """Drop manual edits of the selected items, then re-run the analysis."""
        items = self.selected_items()
        if self._busy or not items:
            return
        self.session.discard_manual_changes([i.id for i in items])
        self.reanalyze()

    def _begin_task(self, phase: str) -> None:
        self._activity = ScanActivity()
        self._progress_key, self._progress_done = ("", 0), 0
        self._abandon_plan_check()
        self._preemptible = None
        self._first_flushed = False
        self._drop_task = False
        self._task_phase = phase
        self._set_busy(True)
        self.undo_button.hide()
        self.progress_bar.setRange(0, 0)
        self.progress_label.setText(f"{phase}…")
        self.statusBar().clearMessage()

    @Slot(object)
    def _on_scan_activity(self, activity: ScanActivity) -> None:
        self._activity = activity  # the counters of the end-of-scan summary

    @Slot(object, object)
    def _on_partial_rows(self, origin: str | None, rows: list[RowNode]) -> None:
        """Streamed rows (immutable snapshots from the worker): queued, applied together every 300 ms."""
        if not self._busy or not rows:
            return
        self._streamed = True
        self._partials.append((origin, rows))
        if not self._first_flushed:  # the first rows are shown at once; the timer batches the next ones
            self._first_flushed = True
            self._partial_timer.stop()
            self._flush_partials()
        elif not self._partial_timer.isActive():
            self._partial_timer.start()

    def _flush_partials(self) -> None:
        """Apply the queued streamed rows incrementally: inserts and dataChanged, never a reset."""
        batches, self._partials = self._partials, []
        if not self._busy or not batches:
            return
        started = time.perf_counter()
        if self._drop_task and self._drop_t0 is not None and not self._drop_first_logged:
            self._drop_first_logged = True
            log.info("drop: first rows in %d ms", (started - self._drop_t0) * 1000)
        groups = False
        for origin, rows in batches:
            if is_pending_batch(rows):
                self._stream_counts[origin] += count_files(rows)
            groups = self.model.apply_partial(rows) or groups
        self._streaming = True
        if groups:  # new folder rows open like after a reset
            self._restoring = True
            try:
                for group in self.model.new_group_ids:  # only the new ones: no walk of the whole proxy
                    index = self.proxy.mapFromSource(self.model.index_of_id(group))
                    if index.isValid() and group not in self._collapsed_groups:
                        self.tree.expand(index)
            finally:
                self._restoring = False
        self._sync_central()
        self._refresh_counts()
        log.debug("streamed rows applied in %.1f ms", (time.perf_counter() - started) * 1000)

    def _finish_streamed(self, rows: list[RowNode]) -> None:
        """End of a task that streamed rows: the session's own rows replace them, keeping the view.

        Same structure: swapped in place. Otherwise one reset, with selection and scroll restored
        (expansion is restored by :meth:`_after_reset`).
        """
        bar = self.tree.verticalScrollBar()
        position = bar.value()
        selected = [item.id for item in (self.model.node_item(self.proxy.mapToSource(i))
                                         for i in self.tree.selectionModel().selectedRows(0))
                    if item is not None]
        if self.model.apply_final(rows):
            selection = self.tree.selectionModel()
            for item_id in selected:
                index = self.proxy.mapFromSource(self.model.index_of_id(item_id))
                if index.isValid():
                    selection.select(index, QItemSelectionModel.SelectionFlag.Select
                                     | QItemSelectionModel.SelectionFlag.Rows)
            bar.setValue(position)

    @Slot(int, int, str)
    def _on_progress(self, done: int, total: int, phase: str) -> None:
        """Footer progress. A phase is told by (name, total): within one the bar never goes back."""
        key = (phase, total)
        if key == self._progress_key and done < self._progress_done:
            return
        self._progress_key, self._progress_done = key, done
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(done)
            self.progress_label.setText(f"{phase} {done:,} / {total:,}…")
        elif phase == PHASE_VERIFY and (self._activity.folders or done):
            self.progress_bar.setRange(0, 0)
            self.progress_label.setText(f"{phase}… {self._activity.folders:,} folders · {done:,} files")
        else:
            self.progress_bar.setRange(0, 0)
            self.progress_label.setText(f"{phase}… {done:,} files" if done else f"{phase}…")

    def _summarize_task(self, cancelled: bool) -> None:
        """Text of the status bar when a scan or a verification ends (``_pending_message``)."""
        if self._verify_result is not None:
            warnings = len(self._verify_result.warnings)
            if warnings and self._pending_message:
                self._pending_message += f" · {_plural(warnings, 'warning')}"
            return
        result = self._scan_result
        if result is None or cancelled:
            return
        counts = self.model.counts()
        summary = (f"Scanned {_plural(self._activity.files, 'file')} · {self.session.rename_estimate()} "
                   f"to rename · {counts['unchanged']} already compliant")
        notes = self._pending_message.rstrip(".")
        self._pending_message = f"{summary} · {notes[:1].lower()}{notes[1:]}" if notes else summary

    def _ask(self, title: str, text: str, confirm: str = "Continue") -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=self)
        yes = box.addButton(confirm, QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is yes

    def _show_error(self, text: str) -> None:
        QMessageBox.critical(self, "CleanName", text)

    def _show_problems(self, title: str, text: str, details: str, ids: list[str] | None = None) -> None:
        box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Ok, self)
        box.setDetailedText(details)
        select = box.addButton("Select", QMessageBox.ButtonRole.ActionRole) if ids else None
        box.exec()
        if select is not None and box.clickedButton() is select:
            self._select_items(ids)

    @Slot(object)
    def _on_scan_finished(self, result: ScanResult) -> None:
        notes = []
        pinned = [i for i in self.session.items if i.id in set(result.pinned_ids)]
        if pinned:
            names = sorted({Path(i.origin).name or i.origin for i in pinned if i.origin})
            notes.append(f"{len(pinned)} already listed in {', '.join(names)} — shown here")
        plain = len(result.duplicates) - len(pinned)
        if plain > 0:
            notes.append(f"{plain} already in the list")
        if result.skipped:
            notes.append(f"{len(result.skipped)} skipped")
        text = ", ".join(notes)
        self._pending_message = text[:1].upper() + text[1:] + "." if text else ""
        self._scan_result = result
        if result.limit_exceeded and not self._allow_exceed:
            limit = self.settings.scan.max_items
            if self._ask("Large folder", f"This folder contains more than {limit} items. Continue?"):
                self._rescan_paths = list(self._current_paths)

    # -- apply / undo ------------------------------------------------------------------------
    def apply(self) -> None:
        """Rename everything that is checked in the source on screen, without any preview."""
        self._start_apply(None)

    def _start_apply(self, only: list[str] | None) -> None:
        """``only``: run these items whatever is checked (None: the checked ones)."""
        if self._busy:
            if self._verify_running() and (only or self._plan_stale or self._apply_count()):
                self._apply_only = only
                # a verification never blocks Apply: it is cancelled, Apply runs, then it restarts
                self._apply_after_preempt = True
                if not self._preempted:
                    self._preempted = True
                    self.worker.cancel()
                    self.statusBar().showMessage("Pausing the refresh to rename…", 6000)
            elif only:
                self.statusBar().showMessage("Busy: click Fix again when the task is done.", 6000)
            return
        # a pending / running plan check never blocks Apply: _begin_task abandons it and the worker
        # builds the plan of the items to rename itself
        if only is None and not self._plan_stale and not self._apply_count():
            return
        accept = self._apply_filter(only)
        if only and not any(accept(i) for i in self.session.items):
            self.statusBar().showMessage("Nothing to do now: this shortcut is offline or waits for its refresh.", 6000)
            return
        self._executing = True
        self._auto_cleanup = None
        self._begin_task("Renaming")
        roots = self._source_roots()
        if roots is None:  # All: the shortcuts
            roots = [Path(b) for b in self.session.bookmarks]
        # the automatic cleanup belongs to the Apply button, not to the Fix of a few rows
        self.worker.apply(self.history, accept, roots if only is None else [])

    def undo_last(self) -> None:
        """Undo the last Apply after a confirmation."""
        view = self.active_view
        if self._busy or (view is not None and view.is_editing()):
            return
        batch = self.session.last_apply_batch(self.history)
        if batch is None:
            self.statusBar().showMessage("Nothing to undo.", 6000)
            return
        count = batch.counts.get("done", 0)
        if not self._ask("Undo Last Apply", f"Undo the last Apply ({_plural(count, 'operation')})?", "Undo"):
            return
        self._executing = True
        self._begin_task("Undoing")
        self.worker.undo(self.history)

    @staticmethod
    def _problem_lines(report: ExecutionReport) -> list[str]:
        lines = []
        for r in report.results:
            if r.state in (OpState.FAILED, OpState.SKIPPED):
                lines.append(f"{r.state.value.upper()}: {r.source}\n    -> {r.target}\n    {r.message}")
        return lines

    @Slot(object)
    def _on_apply_finished(self, report: ExecutionReport) -> None:
        self._sync_shortcut_state(report)
        self._pending_report = ("apply", report)
        self._inplace_final = True  # the rows prebuilt by the worker are swapped in place

    @Slot(object)
    def _on_auto_cleanup_finished(self, result: object) -> None:
        """Automatic mode: the cleanup ran (own history batch) before the renames."""
        self._auto_cleanup = result  # type: ignore[assignment]

    @staticmethod
    def _auto_cleanup_text(report: CleanupReport, action: str) -> str:
        sm = report.summary()
        if action == "delete":
            return f"Cleanup: {_plural(sm['deleted'], 'file')} deleted"
        return f"Cleanup: {_plural(sm['quarantined'], 'file')} quarantined"

    @Slot(object)
    def _on_undo_finished(self, report: ExecutionReport | None) -> None:
        self._sync_shortcut_state(report)
        self._pending_report = ("undo", report)

    def _sync_shortcut_state(self, report: ExecutionReport | None) -> None:
        """Drop renamed items from the saved results and follow renamed or moved shortcuts."""
        changed = False
        if report is not None:
            done = [r.source for r in report.results if r.state is OpState.DONE]
            changed = self.shortcut_state.forget_done(done)
        moves = self.session.take_bookmark_moves()
        if moves:
            changed = self.shortcut_state.remap(moves) or changed
            for old, new in moves:  # the selected shortcut follows its folder
                if self._source == (SOURCE_SHORTCUT, old):
                    self._source = (SOURCE_SHORTCUT, new)
                    self._apply_source_filters()
                self.shortcuts.follow_move(old, new)
            moved = dict(moves)
            if self._magic_folders() & moved.keys():  # a magic folder stays one under its new name
                self._set_watched_folders([
                    {**f, "path": moved[_watched_path(f)]} if _watched_path(f) in moved else f
                    for f in self.settings.watch.folders])
        if changed:
            self._save_shortcut_state()

    def _present_report(self) -> None:
        kind, report = self._pending_report or ("", None)
        self._pending_report = None
        if not kind:
            return
        if report is None:
            self.statusBar().showMessage("Nothing to undo.", 6000)
            return
        summary = report.summary()
        done = summary["done"]
        auto, self._auto_cleanup = self._auto_cleanup, None
        if kind == "apply":
            skipped = len(report.preflight_skipped)
            text = (f"{done} applied, {skipped} skipped (changed on disk / offline)" if skipped
                    else f"Renamed {_plural(done, 'item')}")
            self.undo_button.setVisible(done > 0)
            if auto is not None:
                text = f"{self._auto_cleanup_text(auto[0], self.settings.cleanup.action)} · {text}"
        else:
            text = f"Undid {_plural(done, 'operation')}"
        if report.cancelled:
            text = "Cancelled · " + text
        self.statusBar().showMessage(text)
        problems = [f"SKIPPED: {src}\n    {msg}" for src, msg in report.preflight_skipped.items()]
        problems += self._problem_lines(report)
        if auto is not None:
            problems = [f"CLEANUP ERROR: {c.path}\n    {c.message}" for c in auto[0].all_entries()
                        if c.status == "error"] + problems
        if problems:
            title = "Apply finished with issues" if kind == "apply" else "Undo finished with issues"
            head = (f"{done} applied, {summary['failed']} failed, "
                    f"{summary['skipped'] + len(report.preflight_skipped)} skipped"
                    + (" (changed on disk / offline)." if report.preflight_skipped else "."))
            if auto is not None:
                head += f" ({self._auto_cleanup_text(auto[0], self.settings.cleanup.action)}.)"
            groups = _problem_groups(report)
            moves = [(r.source, r.target) for r in report.results if r.state is OpState.DONE]
            sources = current_paths((src for src, _cause in groups), moves)
            ids = [i.id for i in self.session.items if i.source in sources]
            summary_lines = _problem_summary(groups)
            self._show_problems(title, "\n".join([head, "", *summary_lines]), "\n\n".join(problems), ids)

    @Slot(bool)
    def _on_finished(self, cancelled: bool) -> None:
        self._executing = False
        self._dropped_cache = None
        self._loading.clear()
        preempted, self._preempted = self._preempted, False
        task, self._preemptible = self._preemptible, None
        if preempted and cancelled and task is not None:  # a drop cancelled this automatic work: it restarts later
            if task[0] == "uverify":
                self._requeue_verify.append(task[1])
            elif task[0] == "verify":
                self._stale_pending.update(p for p in task[1] if p in self.session.stale_origins)
            else:
                self._queued_deltas = [*task[1], *(d for d in self._queued_deltas
                                                   if all(d[0] != t[0] for t in task[1]))]
        goto_all, self._goto_all_after_verify = self._goto_all_after_verify, False
        if self._partials and not cancelled:  # streamed rows not shown yet: the final swap needs them
            self._flush_partials()
        self._partial_timer.stop()
        self._partials.clear()
        streamed, self._streamed = self._streamed, False
        self._streaming = False
        self._stream_counts.clear()
        self._set_busy(False)
        self._apply_queued_checks()  # before anything queued (Apply, a drop) can start
        QTimer.singleShot(0, self._run_queued_verify)
        self.model.set_pending(False)
        rows = self.worker.take_prebuilt_rows()  # built on the worker: no tree walk here
        plan_stale = self.worker.take_plan_stale()  # the task left its plan check to the background
        inplace, self._inplace_final = self._inplace_final, False
        if (streamed or inplace) and not cancelled and rows is not None:
            self._finish_streamed(rows)
        else:  # nothing streamed, or cancelled: the streamed rows are rolled back by this one reset
            current = self._current_item() if self._view == VIEW_FILES else None
            keep = ([i.id for i in self.selected_items()], current.id if current is not None else None)
            self.model.reset(rows)
            if keep[0] or keep[1]:  # the rows the user selected meanwhile (by item id) stay selected
                self._restore_selection(*keep)
        plan_origins = self.worker.take_plan_origins()
        if self._drop_task:
            self._log_drop_done(cancelled, plan_stale)
        self._drop_skipped_text = ""
        if self._drop_task and not cancelled:
            result = self._scan_result
            if result is not None and not result.items and result.skipped:
                first = result.skipped[0]
                more = len(result.skipped) - 1
                self._drop_skipped_text = (f'Skipped "{first.path.name}": {first.reason}'
                                           + (f" (+{more} more)" if more else ""))
        if plan_stale:  # verify / cache / add / delta / reanalyze: rows first, plan checked in the background
            self._invalidate_plan(plan_origins, fast=self._drop_task)
        else:
            self._owed_plan_check()
        self._reset_folders()
        self._on_model_changed()
        if self._history_dialog is not None:
            self._history_dialog.refresh()
        self._refresh_shortcuts()
        after_prune, self._after_prune = self._after_prune, None
        if after_prune is not None and not cancelled:
            self._continue_cleanup_refresh(after_prune)
        if goto_all and not cancelled and self._source[0] == SOURCE_DROPS:
            self.shortcuts.select_path(None)
        if self._rescan_paths is not None:
            paths, self._rescan_paths = self._rescan_paths, None
            self.add_paths(paths, allow_exceed=True, origins=self._current_origins)
            return
        self._summarize_task(cancelled)
        review, self._review_pending = self._review_pending, False
        if self._pending_report is not None:
            self._present_report()
        elif review and not cancelled:
            self.shortcuts.select_path(None)  # All shortcuts: nothing hidden by a filter
            self.statusBar().showMessage(f"{self.session.rename_estimate()} to rename from the new items in your shortcuts")
        elif cancelled:
            self.statusBar().showMessage("Cancelled.", 6000)
        elif self._drop_skipped_text:
            self.statusBar().showMessage(self._drop_skipped_text)
        elif self._pending_message:
            self.statusBar().showMessage(self._pending_message)
        self._drop_skipped_text = ""

    def _owed_plan_check(self) -> None:
        """End of a task: a plan check that was owed (dirty origins, or no plan at all) is never lost."""
        if self._plan_stale or self._closed:
            return
        if self._plan_dirty_all:
            self._invalidate_plan(None, fast=True)
        elif self._plan_dirty:
            self._invalidate_plan(set(self._plan_dirty), fast=True)
        elif self.session.plan is None and self.session.items:
            self._invalidate_plan(None, fast=True)

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        if not self._busy:
            self._apply_queued_checks()
        self._loading.clear()
        self._after_prune = None
        self._owed_plan_check()
        self._show_error(f"{message}")

    # -- editing actions ---------------------------------------------------------------------
    def edit_name(self) -> None:
        if self._busy:
            return
        view = self.active_view
        if view is None:
            return
        index = view.currentIndex()
        if not index.isValid():
            return
        column = (self.model.column_of(COL_TRANSFORMED) if view is self.tree
                  else self.folder_model.columns().index(COL_TRANSFORMED))
        target = index.sibling(index.row(), column)
        if target.isValid():
            view.setCurrentIndex(target)
            view.edit(target)

    def set_selected_ignored(self, value: bool) -> None:
        """Ignore (or stop ignoring) the selected rows: remembered, never proposed for renaming."""
        ids = [i.id for i in self.selected_items()
               if (i.content_override == "ignore") != value]
        if ids:
            self._request_content_type(ids, "ignore" if value else None)

    def reset_names(self) -> None:
        if self._busy:
            return
        ids = [i.id for i in self.selected_items() if i.user_name is not None]
        if ids:
            self._begin_edit_task("Resetting names…")
            self.worker.reset_names(ids)

    def remove_selected(self) -> None:
        items = self.selected_items()
        for index in self.tree.selectionModel().selectedRows(0):  # a folder row removes what it holds
            node = self.proxy.mapToSource(index).internalPointer()
            if node is not None and node.group is not None:
                items.extend(n.item for n in _descendants(node))
        if self._busy or not items or self._view != VIEW_FILES or self.tree.is_editing():
            return
        self._begin_edit_task("Removing…")
        self.worker.remove([i.id for i in self.session.linked_to(self.model.subtree_items(items))])

    def _copy(self, field: int) -> None:
        rows = self._selected_rows()
        if rows:
            values = {0: lambda r: r[1], 1: lambda r: r[2], 2: lambda r: str(r[0]),
                      3: lambda r: str(r[3])}[field]
            QGuiApplication.clipboard().setText("\n".join(values(r) for r in rows))

    def reveal_in_finder(self) -> None:
        view = self.active_view
        if view is None:
            return
        for index in view.selectionModel().selectedRows(0):
            if view is self.tree:
                node = self.proxy.mapToSource(index).internalPointer()
                if node is None:
                    continue
                # a folder row has no item (the folder is real, the files below it are the fallback)
                fallbacks = [n.item.source for n in _descendants(node)]
                reveal_in_finder(node.item.source, fallbacks=fallbacks, window=self)
            else:
                row = self.folder_model.row_at(self.folder_proxy.mapToSource(index).row())
                reveal_in_finder(row.path, window=self)

    def _context_menu(self, view: ItemTreeView, pos: QPoint) -> None:
        index = view.indexAt(pos)
        if index.isValid() and not view.selectionModel().isSelected(index):
            view.selectionModel().select(
                index, QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows)
            view.setCurrentIndex(index)
        if not view.selectionModel().selectedRows():
            return
        menu = QMenu(self)
        for action in self._edit_actions():
            if action is None:
                menu.addSeparator()
            else:
                menu.addAction(action)
        menu.exec(view.viewport().mapToGlobal(pos))

    # -- settings / history ------------------------------------------------------------------
    def open_preferences(self) -> None:
        """Show the settings dialog; an accepted change is saved and the list re-analysed."""
        if self._busy:
            return
        dialog = PreferencesDialog(self.settings, self)
        dialog.empty_quarantine_requested.connect(self.empty_quarantine_dialog)
        if dialog.exec() == PreferencesDialog.DialogCode.Accepted:
            self.apply_preferences(dialog.result_settings())

    # -- naming format ----------------------------------------------------------------------
    def open_naming_dialog(self) -> None:
        """Edit the naming formats; the list previews them live, nothing is saved until OK."""
        if self._busy or self._naming_dialog is not None:
            return
        previous = (dataclasses.replace(self.settings.naming), self.settings.clean.word_separator)
        dialog = NamingDialog(previous[0], previous[1], self._naming_sample, self.settings.clean, self)
        self._naming_dialog = dialog
        dialog.changed.connect(self._preview_naming)
        dialog.accepted.connect(lambda: self._naming_done(dialog, previous, True))
        dialog.rejected.connect(lambda: self._naming_done(dialog, previous, False))
        dialog.open()

    def _preview_naming(self, naming: object, separator: object) -> None:
        """Apply formats in memory on the worker; the plan is re-checked after the debounce."""
        self._invalidate_plan(None)  # every target changes
        self.worker.apply_naming(naming, separator)

    def _naming_done(self, dialog: NamingDialog, previous: tuple, accepted: bool) -> None:
        self._naming_dialog = None
        naming, separator = dialog.result_values() if accepted else previous
        if accepted:
            self.settings.naming = dataclasses.replace(naming)
            self.settings.clean.word_separator = separator
            try:
                save_settings(self.settings, self.session.settings_file)
            except OSError as exc:
                self._show_error(f"Could not save the naming format: {exc}")
            self.watch.restart(self.settings)
        if dialog.last_emitted != (naming, separator):
            self._preview_naming(naming, separator)
        if accepted:  # the fingerprint changed: re-save the caches so the next launch finds them valid
            self.worker.save_cache_later()
        dialog.deleteLater()

    def _naming_sample(self, kind: str) -> dict | None:
        """Token fields of the selected item if it is of ``kind``, else the first one in the list."""
        want_movie = kind.startswith("movie")
        wanted = MediaType.MOVIE if want_movie else MediaType.EPISODE
        candidates = [self._current_item(), *self.session.items]
        for item in candidates:
            rel = getattr(item, "release", None)
            if item is None or rel is None or item.is_dir or item.media_type is not wanted \
                    or not rel.title:
                continue
            return naming_format.fields_for(
                rel.title, rel.year, ids=rel.provider_ids, edition=rel.edition,
                resolution=rel.resolution, source=rel.source, languages=rel.languages,
                season=rel.season, episodes=rel.episodes, episode_title=rel.episode_title)
        return None

    def apply_preferences(self, new: Settings) -> None:
        """Adopt ``new`` in place (the session shares the object), persist it, re-analyse if needed."""
        if new == self.settings:
            return
        reanalysis = _analysis_view(new) != _analysis_view(self.settings)
        for field in dataclasses.fields(Settings):
            setattr(self.settings, field.name, getattr(new, field.name))
        try:
            save_settings(self.settings, self.session.settings_file)
        except OSError as exc:
            self._show_error(f"Could not save the settings: {exc}")
        self.watch.restart(self.settings)
        if not reanalysis:
            self.worker.save_cache_later()  # the scan limits are part of the cache fingerprint
            self._update_actions()
            return
        self.session.set_mode(self.session.mode)  # drop the cached analysis context
        self.reanalyze()

    def show_history(self) -> None:
        if self._history_dialog is None:
            self._history_dialog = HistoryDialog(self.history, self.settings, self)
            self._history_dialog.undo_requested.connect(self.undo_batch)
        else:
            self._history_dialog.refresh()
        self._history_dialog.show()
        self._history_dialog.raise_()

    # -- watched folders -----------------------------------------------------------------------
    def start_watching(self) -> None:
        if not self._closed:
            self.watch.start(self.settings)

    def _watched_folders_dialog(self) -> WatchDialog:
        if self._watch_dialog is None:
            self._watch_dialog = WatchDialog(self.settings, self.watch, self)
            self._watch_dialog.folders_changed.connect(self._set_watched_folders)
            self._watch_dialog.undo_requested.connect(self.undo_batch)
        else:
            self._watch_dialog.refresh()
        return self._watch_dialog

    def show_watched_folders(self) -> None:
        dialog = self._watched_folders_dialog()
        dialog.show()
        dialog.raise_()

    def _set_watched_folders(self, folders: list) -> None:
        self.settings.watch.folders = folders
        try:
            save_settings(self.settings, self.session.settings_file)
        except OSError as exc:
            self._show_error(f"Could not save the settings: {exc}")
        self.watch.start(self.settings)
        if self._watch_dialog is not None:
            self._watch_dialog._fill_folders()
        self._refresh_shortcuts(check=False)  # gold icons

    def undo_batch(self, batch_id: str) -> None:
        """Undo a confirmed batch in the worker (the confirmation is asked by the dialog)."""
        if self._busy:
            return
        self._executing = True
        self._begin_task("Undoing")
        self.worker.undo_batch(self.history, batch_id)

    # -- junk-file cleanup -------------------------------------------------------------------
    def clean_directory(self, roots: list[Path] | None = None) -> CleanupDialog | None:
        """Open the Clean Directory dialog (detection starts at once; nothing is written).

        ``roots``: only these folders are offered (e.g. one shortcut); default: every root."""
        if self._busy or self._cleanup_dialog is not None:
            return None
        dialog = CleanupDialog(self.session, self.history, self, roots=roots)
        dialog.busy_changed.connect(self._set_dialog_busy)
        dialog.finished.connect(lambda _r, d=dialog: self._cleanup_closed(d))
        self._cleanup_dialog = dialog
        dialog.open()
        dialog.start_detection()
        return dialog

    def empty_quarantine_dialog(self) -> EmptyQuarantineDialog | None:
        """Open the Empty Quarantine dialog (permanent deletion, typed confirmation)."""
        if self._busy or self._quarantine_dialog is not None:
            return None
        dialog = EmptyQuarantineDialog(self.session, self.history, self)
        dialog.busy_changed.connect(self._set_dialog_busy)
        dialog.finished.connect(lambda _r, d=dialog: self._quarantine_closed(d))
        self._quarantine_dialog = dialog
        dialog.open()
        dialog.start()
        return dialog

    def _set_dialog_busy(self, busy: bool) -> None:
        self._dialog_busy = busy

    def _quarantine_closed(self, dialog: EmptyQuarantineDialog) -> None:
        self._quarantine_dialog = None
        dialog.deleteLater()

    def _cleanup_closed(self, dialog: CleanupDialog) -> None:
        self._cleanup_dialog = None
        roots = dialog.checked_roots()
        changed = dialog.changed
        dialog.deleteLater()
        if changed:
            self.refresh_after_cleanup(roots)

    def refresh_after_cleanup(self, roots: list[Path]) -> None:
        """After a cleanup or a restoration: drop vanished items, then re-verify or re-analyse."""
        if self._busy:
            return
        self._after_prune = list(roots)  # continued in _on_finished, once the worker has pruned
        self._begin_task("Refreshing")
        self.worker.prune_missing()

    def _continue_cleanup_refresh(self, roots: list[Path]) -> None:
        """Second half of :meth:`refresh_after_cleanup`, after the vanished items were pruned."""
        if self._busy:
            return
        touched = [b for b in self.session.bookmarks
                   if any(Path(b) == r or r in Path(b).parents or Path(b) in r.parents for r in roots)]
        if touched:
            self.verify(touched, background=True)
        elif self.session.items:
            self.reanalyze()
        else:
            self.model.reset()
            self.folder_model.reset()
            self._on_model_changed()

    # -- misc --------------------------------------------------------------------------------
    def _about(self) -> None:
        QMessageBox.about(self, "About CleanName",
                          f"CleanName {__version__}\nIn-place Plex organisation of media files.")

    def _quit(self) -> None:
        QApplication.closeAllWindows()

    # -- drag and drop -----------------------------------------------------------------------
    def _can_drop(self, mime: QMimeData) -> bool:
        return not self._closed and bool(paths_from_mime(mime))  # during a task it is queued

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._can_drop(event.mimeData()):
            event.acceptProposedAction()
            self.central.set_drop_active(True)
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self._can_drop(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self.central.set_drop_active(False)
        event.accept()

    def dropEvent(self, event) -> None:  # noqa: N802
        self.central.set_drop_active(False)
        paths = paths_from_mime(event.mimeData())
        if self._closed or not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        urls = [u.toString() for u in event.mimeData().urls()]
        log.info("drop: raw URLs %s", urls)
        self.add_paths(paths)

    # -- lifecycle ---------------------------------------------------------------------------
    #: total time the window waits for its threads at quit; a thread still stuck then (a blocked NAS
    #: call) is left alone and the process leaves through :func:`_hard_exit`
    SHUTDOWN_GRACE_MS = 2000

    def shutdown(self) -> None:
        """Cancel running work and stop the threads within :attr:`SHUTDOWN_GRACE_MS` (idempotent).

        A thread that is still running afterwards is never destroyed (Qt would abort the process): it is
        kept alive and the process exits cleanly once the state is saved.
        """
        if self._shutdown_done:
            return
        self._shutdown_done = True
        deadline = time.monotonic() + self.SHUTDOWN_GRACE_MS / 1000

        def left() -> int:
            return max(0, int((deadline - time.monotonic()) * 1000))

        self.worker.abort()
        self.watch.stop(0)  # no new entry is started from now on
        parse_memo.shutdown_pool()  # parse pool processes: never waited for
        self._thread.quit()
        self._index_runner.request_stop()
        stuck = not abandon_if_running(self._thread, left())
        stuck = not self._index_runner.stop(left()) or stuck
        stuck = not self.volumes.stop(left()) or stuck
        stuck = not self.sizes.shutdown(left()) or stuck
        # an idle worker blocked on a volume is a daemon thread; one that is moving files is like a stuck Apply
        stuck = (not self.watch.stop(left() / 1000) and self.watch.busy.is_set()) or stuck
        if stuck:
            log.warning("a thread is blocked in a disk call: leaving the process directly")
            _hard_exit(0)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._executing or self._dialog_busy or self.watch.busy.is_set():
            self.statusBar().showMessage("Renaming in progress: please wait.", 4000)
            event.ignore()
            return
        if not self._closed:
            self._closed = True
            if "updater" in self.__dict__:
                self.updater.cancel.set()
            self._check_queue.clear()
            self._check_overlay.clear()
            self._clear_waiting_drop()
            self._save_state()
            self.shutdown()
        super().closeEvent(event)


def _shutdown_at_exit(ref: weakref.ref) -> None:
    """Interpreter exit: stop the threads of a window that is still alive (``shutdown`` is idempotent)."""
    window = ref()
    if window is not None:
        with contextlib.suppress(RuntimeError):  # C++ side already deleted: its threads went with it
            window.shutdown()


def _hard_exit(code: int) -> None:
    """Leave the process now (state is already saved): a blocked NAS call cannot be interrupted, and
    destroying its thread would abort the process. Tests replace this function."""
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001
            pass
    os._exit(code)


def _warm_up_parser() -> None:
    """Import guessit (and run it once) in a daemon thread: the first drop does not pay for it."""
    def work() -> None:
        try:
            from guessit import guessit
            guessit("Warm.Up.2020.1080p.BluRay-GRP", {"name_only": True})
        except Exception:  # noqa: BLE001 - only a warm-up
            log.debug("guessit warm-up failed", exc_info=True)

    threading.Thread(target=work, name="guessit-warmup", daemon=True).start()


def run_gui(argv: list[str], *, diagnostics: bool | None = None) -> int:
    """Create the QApplication, show the main window and run the event loop.

    ``diagnostics`` (default: on, except under pytest) installs the UI-freeze watchdog and the
    exception hook; ``CLEANNAME_DEBUG=1`` turns on the DEBUG timings of the log.
    """
    setup_logging(logging.DEBUG if os.environ.get("CLEANNAME_DEBUG") else logging.INFO)
    log_session_start(__version__, qVersion())
    if diagnostics is None:
        diagnostics = "PYTEST_CURRENT_TEST" not in os.environ
    sys.setswitchinterval(0.0005)  # worker threads hold the GIL: Qt->Python callbacks must not wait 5 ms each
    app = QApplication.instance() or QApplication(["cleanname", *argv])
    app.setApplicationName("CleanName")
    app.setApplicationDisplayName("CleanName")
    icon = load_app_icon()
    if icon is not None:
        app.setWindowIcon(icon)
    settings = load_settings()
    window = MainWindow(settings)
    window.show()
    QTimer.singleShot(1000, window.start_watching)
    QTimer.singleShot(300, window.run_startup_verify)  # once the window is up
    if diagnostics:  # real launch only (tests keep their imports lazy)
        QTimer.singleShot(600, _warm_up_parser)
        QTimer.singleShot(2000, window.run_startup_update_check)
    watchdog = None
    if diagnostics:
        install_excepthook()
        install_crash_logging()
        watchdog = UiWatchdog(app)
        watchdog.start()
    try:
        return int(app.exec())
    finally:
        if watchdog is not None:
            watchdog.stop()
        window.close()
        window.shutdown()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run_gui(sys.argv[1:]))
