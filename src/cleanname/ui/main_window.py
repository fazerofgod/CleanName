"""Main window of CleanName: toolbar, table, drag and drop, details dock and status bar."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QByteArray, QItemSelectionModel, QMimeData, QPoint, Qt, QThread, Slot
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDockWidget,
    QFileDialog,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from cleanname import __version__
from cleanname.core.config import Settings, load_settings
from cleanname.core.models import MediaItem, Mode
from cleanname.core.scanner import ScanResult
from cleanname.core.session import Session
from cleanname.logging_setup import setup_logging
from cleanname.ui import style
from cleanname.ui.details_panel import DetailsPanel
from cleanname.ui.table_model import (
    COL_CONFIDENCE,
    COL_DESTINATION,
    COL_INCLUDE,
    COL_LINKED,
    COL_ORIGINAL,
    COL_STATUS,
    COL_TRANSFORMED,
    COL_TYPE,
    COL_WARNINGS,
    STATUS_FILTERS,
    TYPE_FILTERS,
    ItemFilterProxy,
    ItemTableModel,
    destination_path,
)
from cleanname.ui.ui_state import load_ui_state, save_ui_state, ui_state_path
from cleanname.ui.widgets import CentralArea, ItemTableView, SegmentedControl
from cleanname.ui.workers import AnalysisWorker, needs_confirmation

log = logging.getLogger(__name__)

MODES = [Mode.CLEAN, Mode.RENAME, Mode.ORGANIZE]
MODE_LABELS = {Mode.CLEAN: "Clean", Mode.RENAME: "Rename", Mode.ORGANIZE: "Organize for Plex"}
_DEFAULT_WIDTHS = {COL_TYPE: 130, COL_STATUS: 120, COL_CONFIDENCE: 90, COL_DESTINATION: 320,
                   COL_LINKED: 64, COL_WARNINGS: 80}


def paths_from_mime(mime: QMimeData) -> list[Path]:
    """Local file paths carried by a drop (Finder URLs)."""
    if not mime.hasUrls():
        return []
    return [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile() and url.toLocalFile()]


class MainWindow(QMainWindow):
    """Top-level window. It only presents the Session and forwards user intents to it."""

    def __init__(self, settings: Settings, *, state_path: Path | None = None) -> None:
        super().__init__()
        self.settings = settings
        self._state_path = state_path or ui_state_path()
        self._state = load_ui_state(self._state_path)
        self.session = Session(settings, self._initial_mode())
        self._busy = False
        self._allow_exceed = False
        self._current_paths: list[Path] = []
        self._rescan_paths: list[Path] | None = None
        self._pending_message = ""
        self._col_widths: dict[str, int] = {
            k: int(v) for k, v in (self._state.get("columns") or {}).items()
            if isinstance(v, int | float)}
        self._configuring_header = False
        self._closed = False

        self.setWindowTitle("CleanName")
        self.setAcceptDrops(True)
        self.resize(1180, 720)
        if hasattr(self, "setUnifiedTitleAndToolBarOnMac"):
            self.setUnifiedTitleAndToolBarOnMac(True)

        self.model = ItemTableModel(self.session, self)
        self.proxy = ItemFilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self._build_central()
        self._build_actions()
        self._build_toolbar()
        self._build_menus()
        self._build_dock()
        self._build_status_bar()
        self._start_worker()
        self._wire()
        self._restore_state()
        self._sync_mode_widgets()
        self._on_model_changed()
        self._update_actions()

    # -- construction ------------------------------------------------------------------------
    def _initial_mode(self) -> Mode:
        for candidate in (self._state.get("mode"), self.settings.default_mode):
            try:
                return Mode(candidate)
            except ValueError:
                continue
        return Mode.CLEAN

    def _build_central(self) -> None:
        self.central = CentralArea(self)
        empty = QWidget()
        box = QVBoxLayout(empty)
        box.addStretch(1)
        title = QLabel("Drop files or folders here")
        font = title.font()
        font.setPointSize(font.pointSize() + 8)
        title.setFont(font)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle = QLabel("or use Add Files… / Add Folder…")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setEnabled(False)
        box.addWidget(title)
        box.addWidget(subtitle)
        box.addStretch(1)
        self.empty_state = empty
        self.table = ItemTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.central.addWidget(self.empty_state)
        self.central.addWidget(self.table)
        self.setCentralWidget(self.central)
        self._configure_header()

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
        self.act_reanalyze = self._action("Re-analyze", self.reanalyze, "Ctrl+R")
        self.act_close = self._action("Close", self.close, "Ctrl+W")
        self.act_about = self._action("About CleanName", self._about, role=QAction.MenuRole.AboutRole)
        self.act_quit = self._action("Quit CleanName", self._quit, "Ctrl+Q", role=QAction.MenuRole.QuitRole)

        self.mode_group = QActionGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_actions: dict[Mode, QAction] = {}
        for number, mode in enumerate(MODES, start=1):
            action = QAction(MODE_LABELS[mode], self)
            action.setCheckable(True)
            action.setShortcut(f"Ctrl+{number}")
            action.triggered.connect(lambda _c=False, m=mode: self.set_mode(m))
            self.mode_group.addAction(action)
            self.mode_actions[mode] = action

        self.act_edit = self._action("Edit Name", self.edit_name, "F2")
        self.act_reset = self._action("Reset Name", self.reset_names)
        self.act_toggle = self._action("Include/Exclude", self.toggle_included)
        self.act_remove = self._action("Remove from List", self.remove_selected,
                                       ["Backspace", "Delete"])
        for action in (self.act_edit, self.act_remove):
            action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self.table.addAction(action)
        self.act_copy_original = self._action("Copy Original Name", lambda: self._copy(
            lambda i: i.source.name))
        self.act_copy_new = self._action("Copy New Name", lambda: self._copy(
            lambda i: i.final_name), "Ctrl+C")
        self.act_copy_source = self._action("Copy Source Path", lambda: self._copy(
            lambda i: str(i.source)), "Ctrl+Alt+C")
        self.act_copy_dest = self._action("Copy Destination Path", lambda: self._copy(
            lambda i: str(destination_path(i, self.session.mode))))
        self.act_reveal = self._action("Reveal in Finder", self.reveal_in_finder)
        self.act_reanalyze_selected = self._action("Re-analyze Selected", self.reanalyze_selected)
        self.act_find = self._action("Find", lambda: (self.search.setFocus(), self.search.selectAll()),
                                     "Ctrl+F")

    def _build_toolbar(self) -> None:
        bar = QToolBar("Main", self)
        bar.setMovable(False)
        bar.setFloatable(False)
        self.addToolBar(bar)
        self.toolbar = bar
        self.segmented = SegmentedControl([MODE_LABELS[m] for m in MODES])
        for button, mode in zip(self.segmented.buttons, MODES, strict=True):
            button.setToolTip(f"{MODE_LABELS[mode]} ({self.mode_actions[mode].shortcut().toString()})")
        self.segmented.selected.connect(lambda i: self.mode_actions[MODES[i]].trigger())
        bar.addWidget(self.segmented)
        bar.addSeparator()
        bar.addAction(self.act_add_files)
        bar.addAction(self.act_add_folder)
        bar.addAction(self.act_reanalyze)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bar.addWidget(spacer)
        self.type_combo = QComboBox()
        for label, key in TYPE_FILTERS:
            self.type_combo.addItem(label, key)
        self.type_combo.setToolTip("Filter by type")
        self.status_combo = QComboBox()
        for label, key in STATUS_FILTERS:
            self.status_combo.addItem(label, key)
        self.status_combo.setToolTip("Filter by status")
        bar.addWidget(QLabel("Type "))
        bar.addWidget(self.type_combo)
        bar.addWidget(QLabel(" Status "))
        bar.addWidget(self.status_combo)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(220)
        bar.addWidget(self.search)

    def _build_menus(self) -> None:
        bar = self.menuBar()
        app_menu = bar.addMenu("CleanName")
        app_menu.addAction(self.act_about)
        app_menu.addAction(self.act_quit)
        file_menu = bar.addMenu("File")
        file_menu.addAction(self.act_add_files)
        file_menu.addAction(self.act_add_folder)
        file_menu.addSeparator()
        file_menu.addAction(self.act_close)
        edit_menu = bar.addMenu("Edit")
        for action in self._edit_actions():
            if action is None:
                edit_menu.addSeparator()
            else:
                edit_menu.addAction(action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.act_find)
        view_menu = bar.addMenu("View")
        for mode in MODES:
            view_menu.addAction(self.mode_actions[mode])
        view_menu.addSeparator()
        self.view_menu = view_menu
        self._filter_actions: dict[QComboBox, list[QAction]] = {}
        filter_menu = view_menu.addMenu("Filter")
        self._add_filter_submenu(filter_menu, "Type", TYPE_FILTERS, self.type_combo)
        self._add_filter_submenu(filter_menu, "Status", STATUS_FILTERS, self.status_combo)

    def _edit_actions(self) -> list[QAction | None]:
        return [self.act_edit, self.act_reset, self.act_toggle, self.act_remove, None,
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
        self.dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        self.dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)
        self.act_details = self.dock.toggleViewAction()
        self.act_details.setText("Show Details")
        self.act_details.setShortcut("Ctrl+I")
        self.view_menu.insertAction(self.view_menu.actions()[-1], self.act_details)

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        self.counts_label = QLabel()
        self.progress_label = QLabel()
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximumWidth(180)
        self.progress_bar.setTextVisible(False)
        self.cancel_button = QPushButton("Cancel")
        for widget in (self.progress_label, self.progress_bar, self.cancel_button):
            widget.setVisible(False)
            bar.addPermanentWidget(widget)
        bar.addPermanentWidget(self.counts_label)

    def _start_worker(self) -> None:
        self._thread = QThread(self)
        self._thread.setObjectName("cleanname-analysis")
        self.worker = AnalysisWorker(self.session)
        self.worker.moveToThread(self._thread)
        self.worker.progress.connect(self._on_progress)
        self.worker.scan_finished.connect(self._on_scan_finished)
        self.worker.finished.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self._thread.start()

    def _wire(self) -> None:
        self.search.textChanged.connect(self.proxy.set_text_filter)
        self.type_combo.currentIndexChanged.connect(
            lambda _i: self.proxy.set_type_filter(self.type_combo.currentData()))
        self.status_combo.currentIndexChanged.connect(
            lambda _i: self.proxy.set_status_filter(self.status_combo.currentData()))
        self.cancel_button.clicked.connect(self.worker.cancel)
        self.table.edit_requested.connect(self.edit_name)
        self.table.toggle_requested.connect(self.toggle_included)
        self.table.customContextMenuRequested.connect(self._context_menu)
        selection = self.table.selectionModel()
        selection.selectionChanged.connect(lambda *_: self._on_selection_changed())
        selection.currentChanged.connect(lambda *_: self._on_selection_changed())
        self.proxy.modelReset.connect(self._configure_header)
        for signal in (self.model.dataChanged, self.model.modelReset, self.proxy.rowsInserted,
                       self.proxy.rowsRemoved):
            signal.connect(lambda *_: self._on_model_changed())
        self.dock.visibilityChanged.connect(lambda _v: self._refresh_details())
        self.details.linked_include_toggled.connect(self._on_linked_toggled)
        header = self.table.horizontalHeader()
        header.sectionResized.connect(self._on_section_resized)

    # -- state -------------------------------------------------------------------------------
    def _restore_state(self) -> None:
        geometry = self._state.get("geometry")
        if isinstance(geometry, str):
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
        self.dock.setVisible(bool(self._state.get("details_visible", False)))

    def _save_state(self) -> None:
        self._state.update({
            "geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
            "columns": dict(self._col_widths),
            "details_visible": self.dock.isVisibleTo(self),
            "mode": self.session.mode.value,
        })
        save_ui_state(self._state, self._state_path)

    def _last_dir(self) -> str:
        saved = self._state.get("last_dir")
        if isinstance(saved, str) and Path(saved).is_dir():
            return saved
        downloads = Path.home() / "Downloads"
        return str(downloads if downloads.is_dir() else Path.home())

    def _remember_dir(self, path: Path) -> None:
        folder = path if path.is_dir() else path.parent
        self._state["last_dir"] = str(folder)

    # -- header ------------------------------------------------------------------------------
    def _configure_header(self) -> None:
        header = self.table.horizontalHeader()
        self._configuring_header = True
        try:
            for col, key in enumerate(self.model.columns()):
                if key in (COL_ORIGINAL, COL_TRANSFORMED):
                    header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
                elif key == COL_INCLUDE:
                    header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
                    header.resizeSection(col, 30)
                else:
                    header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
                    header.resizeSection(col, self._col_widths.get(key, _DEFAULT_WIDTHS.get(key, 100)))
        finally:
            self._configuring_header = False

    def _on_section_resized(self, col: int, _old: int, new: int) -> None:
        if self._configuring_header or col >= len(self.model.columns()):
            return
        key = self.model.column_key(col)
        if key not in (COL_INCLUDE, COL_ORIGINAL, COL_TRANSFORMED):
            self._col_widths[key] = new

    # -- selection helpers -------------------------------------------------------------------
    def selected_items(self) -> list[MediaItem]:
        rows = self.table.selectionModel().selectedRows()
        return [self.model.item_at(self.proxy.mapToSource(i).row())
                for i in sorted(rows, key=lambda i: i.row())]

    def _current_item(self) -> MediaItem | None:
        index = self.table.currentIndex()
        if index.isValid():
            return self.model.item_at(self.proxy.mapToSource(index).row())
        selected = self.selected_items()
        return selected[0] if selected else None

    # -- busy / actions ----------------------------------------------------------------------
    @property
    def is_busy(self) -> bool:
        return self._busy

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.model.set_editable(not busy)
        for widget in (self.progress_label, self.progress_bar, self.cancel_button):
            widget.setVisible(busy)
        self.segmented.setEnabled(not busy)
        self._update_actions()

    def _update_actions(self) -> None:
        busy = self._busy
        selected = bool(self.table.selectionModel().selectedRows()) if hasattr(self, "table") else False
        for action in (self.act_add_files, self.act_add_folder, *self.mode_actions.values()):
            action.setEnabled(not busy)
        self.act_reanalyze.setEnabled(not busy and bool(self.session.items))
        for action in (self.act_edit, self.act_reset, self.act_toggle, self.act_remove,
                       self.act_reanalyze_selected):
            action.setEnabled(not busy and selected)
        for action in (self.act_copy_original, self.act_copy_new, self.act_copy_source,
                       self.act_copy_dest, self.act_reveal):
            action.setEnabled(selected)

    def _on_selection_changed(self) -> None:
        self._update_actions()
        self._refresh_details()

    def _on_model_changed(self) -> None:
        self.central.setCurrentIndex(1 if self.session.items else 0)
        c = self.session.counts()
        self.counts_label.setText(
            f"{c['total']} items · {c['ready']} ready · {c['review']} need review "
            f"· {c['error']} errors · {c['unchanged']} unchanged · {c['excluded']} excluded")
        self._update_actions()
        self._refresh_details()

    def _refresh_details(self) -> None:
        if not hasattr(self, "dock") or not self.dock.isVisibleTo(self):
            return
        selected = self.selected_items()
        item = self._current_item() if selected else None
        self.details.show_item(item, self.session.linked(item) if item else [], len(selected))

    # -- modes -------------------------------------------------------------------------------
    def _sync_mode_widgets(self) -> None:
        mode = self.session.mode
        self.mode_actions[mode].setChecked(True)
        self.segmented.set_current(MODES.index(mode))

    def set_mode(self, mode: Mode) -> None:
        """Switch mode, update the session and re-run the analysis."""
        if self._busy or mode is self.session.mode:
            self._sync_mode_widgets()
            return
        self.session.set_mode(mode)
        self._sync_mode_widgets()
        self.proxy.sort(-1)
        self.table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self.model.reset()
        self._state["mode"] = mode.value
        self.reanalyze()

    # -- adding / analysing ------------------------------------------------------------------
    def add_files_dialog(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(self, "Add Files", self._last_dir())
        if names:
            self._remember_dir(Path(names[0]))
            self.add_paths([Path(n) for n in names])

    def add_folder_dialog(self) -> None:
        name = QFileDialog.getExistingDirectory(self, "Add Folder", self._last_dir())
        if name:
            self._remember_dir(Path(name))
            self.add_paths([Path(name)])

    def add_paths(self, paths: list[Path], *, allow_exceed: bool = False) -> None:
        """Scan then analyse ``paths`` in the background (ignored while busy)."""
        if self._busy or not paths:
            return
        self._current_paths = list(paths)
        self._allow_exceed = allow_exceed
        self._pending_message = ""
        self._begin_task("Scanning")
        self.worker.add_paths(self._current_paths, allow_exceed)

    def reanalyze(self) -> None:
        if self._busy or not self.session.items:
            return
        self._begin_task("Analyzing")
        self.worker.reanalyze()

    def reanalyze_selected(self) -> None:
        """Drop manual edits of the selected items, then re-run the analysis."""
        items = self.selected_items()
        if self._busy or not items:
            return
        self.session.discard_manual_changes([i.id for i in items])
        self.reanalyze()

    def _begin_task(self, phase: str) -> None:
        self._set_busy(True)
        self.progress_bar.setRange(0, 0)
        self.progress_label.setText(f"{phase}…")
        self.statusBar().clearMessage()

    @Slot(int, int, str)
    def _on_progress(self, done: int, total: int, phase: str) -> None:
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(done)
            self.progress_label.setText(f"{phase}… {done}/{total}")
        else:
            self.progress_bar.setRange(0, 0)
            self.progress_label.setText(f"{phase}… {done}" if done else f"{phase}…")

    def _ask(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(self, title, text,
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.Yes)
        return answer == QMessageBox.StandardButton.Yes

    def _show_error(self, text: str) -> None:
        QMessageBox.critical(self, "CleanName", text)

    @Slot(object)
    def _on_scan_finished(self, result: ScanResult) -> None:
        notes = []
        if result.duplicates:
            notes.append(f"{len(result.duplicates)} already in the list")
        if result.skipped:
            notes.append(f"{len(result.skipped)} skipped")
        self._pending_message = ", ".join(notes)
        if not needs_confirmation(result, self._allow_exceed):
            return
        if result.limit_exceeded and not self._allow_exceed:
            limit = self.settings.scan.max_items
            if self._ask("Large folder", f"This folder contains more than {limit} items. Continue?"):
                self._rescan_paths = list(self._current_paths)
            self.worker.proceed(False)
            return
        text = "\n\n".join(result.warnings) + "\n\nContinue?"
        self.worker.proceed(self._ask("Library folder", text))

    @Slot(bool)
    def _on_finished(self, cancelled: bool) -> None:
        self._set_busy(False)
        self.model.reset()
        if self._rescan_paths is not None:
            paths, self._rescan_paths = self._rescan_paths, None
            self.add_paths(paths, allow_exceed=True)
            return
        if cancelled:
            self.statusBar().showMessage("Analysis cancelled.", 6000)
        elif self._pending_message:
            self.statusBar().showMessage(self._pending_message.capitalize() + ".", 8000)

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        self._show_error(f"The analysis failed: {message}")

    # -- editing actions ---------------------------------------------------------------------
    def edit_name(self) -> None:
        if self._busy:
            return
        current = self._current_item()
        if current is None:
            return
        row = self.model.row_of(current)
        index = self.proxy.mapFromSource(self.model.index(row, self.model.column_of(COL_TRANSFORMED)))
        if index.isValid():
            self.table.setCurrentIndex(index)
            self.table.edit(index)

    def reset_names(self) -> None:
        if self._busy:
            return
        for item in self.selected_items():
            if item.user_name is not None:
                self.model.set_user_name(item, None)

    def toggle_included(self) -> None:
        items = self.selected_items()
        if self._busy or not items:
            return
        value = not all(i.included for i in items)
        for item in items:
            self.model.set_included(item, value)

    def remove_selected(self) -> None:
        items = self.selected_items()
        if self._busy or not items or self.table.state() == self.table.State.EditingState:
            return
        self.model.remove_items(items)

    def _copy(self, getter) -> None:
        items = self.selected_items()
        if items:
            QGuiApplication.clipboard().setText("\n".join(getter(i) for i in items))

    def reveal_in_finder(self) -> None:
        for item in self.selected_items():
            subprocess.run(["open", "-R", str(item.source)], check=False)

    def _on_linked_toggled(self, item_id: str, checked: bool) -> None:
        sidecar = next((i for i in self.session.items if i.id == item_id), None)
        if sidecar is not None and not self._busy:
            self.model.set_included(sidecar, checked)

    def _context_menu(self, pos: QPoint) -> None:
        index = self.table.indexAt(pos)
        if index.isValid() and not self.table.selectionModel().isSelected(index):
            self.table.selectionModel().select(
                index, QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows)
            self.table.setCurrentIndex(index)
        if not self.selected_items():
            return
        menu = QMenu(self)
        for action in self._edit_actions():
            if action is None:
                menu.addSeparator()
            else:
                menu.addAction(action)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # -- misc --------------------------------------------------------------------------------
    def _about(self) -> None:
        QMessageBox.about(self, "About CleanName",
                          f"CleanName {__version__}\nCleaning, renaming and Plex organisation of media files.")

    def _quit(self) -> None:
        QApplication.closeAllWindows()

    # -- drag and drop -----------------------------------------------------------------------
    def _can_drop(self, mime: QMimeData) -> bool:
        return not self._busy and bool(paths_from_mime(mime))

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
        if self._busy or not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.add_paths(paths)

    # -- lifecycle ---------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Cancel running work and stop the worker thread (idempotent)."""
        self.worker.cancel()
        self.worker.proceed(False)
        self._thread.quit()
        if not self._thread.wait(10000):
            log.warning("analysis thread did not stop in time")

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closed:
            self._closed = True
            self._save_state()
            self.shutdown()
        super().closeEvent(event)


def run_gui(argv: list[str]) -> int:
    """Create the QApplication, show the main window and run the event loop."""
    setup_logging()
    app = QApplication.instance() or QApplication(["cleanname", *argv])
    app.setApplicationName("CleanName")
    app.setApplicationDisplayName("CleanName")
    settings = load_settings()
    window = MainWindow(settings)
    window.show()
    try:
        return int(app.exec())
    finally:
        window.close()
        window.shutdown()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run_gui(sys.argv[1:]))
