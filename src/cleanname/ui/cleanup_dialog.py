"""Clean Directory: modal dialog detecting junk files (dry run), selecting and cleaning them.

Presentation only. The detection and the execution run in a :class:`CleanupWorker` thread through
the session (``cleanup_detect`` writes nothing; ``cleanup_execute`` is the executor, the only code
that writes). Grouping, totals, texts and the JSON report come from ``core.cleanup_view``.

States: ``idle`` -> ``detecting`` -> ``ready`` -> ``executing`` -> ``report`` (-> ``restoring``).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QFont, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.core import cleanup_view as view
from cleanname.core import volume_state
from cleanname.core.cleanup import DELETE, QUARANTINE, CleanupCandidate, CleanupReport, whole_root_kind
from cleanname.core.history import HistoryStore
from cleanname.core.session import Session
from cleanname.ui import style
from cleanname.ui.widgets import ApplyButton, ControlButton, ElidedLabel, SegmentedControl
from cleanname.ui.workers import CleanupActivity, CleanupWorker, WorkerThread

DELETE_WORD = "delete"
MAX_LOG_LINES = 3000
_COLUMNS = ["Name", "Location", "Size", "Rule", "Action"]
_REPORT_COLUMNS = ["Name", "Location", "Status", "Message"]
_PAGE_PROGRESS, _PAGE_TREE, _PAGE_REPORT = 0, 1, 2
_ACTIONS = (QUARANTINE, DELETE)
_FILE_FLAGS = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable
_GROUP_FLAGS = _FILE_FLAGS | Qt.ItemFlag.ItemIsAutoTristate
_PLAIN_FLAGS = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable


class TypedConfirmDialog(QDialog):
    """Confirmation that needs the word ``delete`` typed: the button stays disabled until then."""

    def __init__(self, title: str, text: str, button: str = "Delete Permanently",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(style.PAGE_MARGIN, style.PAGE_MARGIN, style.PAGE_MARGIN,
                                  style.PAGE_MARGIN)
        layout.setSpacing(12)
        self.text_label = QLabel(text)
        self.text_label.setWordWrap(True)
        self.warning_label = QLabel("Permanent — cannot be undone")
        style.themed_label_color(self.warning_label, lambda t: t.red, " font-weight: 600;")
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(f"Type “{DELETE_WORD}” to confirm")
        self.cancel_button = ControlButton("Cancel")
        self.confirm_button = QPushButton(button)
        self.confirm_button.setEnabled(False)
        self.confirm_button.setAutoDefault(False)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.cancel_button)
        row.addWidget(self.confirm_button)
        for widget in (self.text_label, self.warning_label, self.edit):
            layout.addWidget(widget)
        layout.addLayout(row)
        self.edit.textChanged.connect(
            lambda text: self.confirm_button.setEnabled(text.strip() == DELETE_WORD))
        self.cancel_button.clicked.connect(self.reject)
        self.confirm_button.clicked.connect(self.accept)
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))

    @staticmethod
    def ask(title: str, text: str, parent: QWidget | None = None) -> bool:
        dialog = TypedConfirmDialog(title, text, parent=parent)
        return dialog.exec() == QDialog.DialogCode.Accepted


def _home_short(path: Path) -> str:
    text = str(path)
    home = str(Path.home())
    return "~" + text[len(home):] if text == home or text.startswith(home + "/") else text


class CleanupDialog(QDialog):
    """Roots -> detection (dry run) -> candidate tree -> confirmation -> report."""

    #: True while a cleanup or a restoration is running (the main window must not quit)
    busy_changed = Signal(bool)

    def __init__(
        self, session: Session, history: HistoryStore, parent: QWidget | None = None, *,
        roots: list[Path] | None = None,
        confirm: Callable[[str, str], bool] | None = None,
        confirm_delete: Callable[[str], bool] | None = None,
        confirm_scan: Callable[[str], bool] | None = None,
        save_path: Callable[[str], str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self.history = history
        self._confirm = confirm or self._ask
        self._confirm_delete = confirm_delete or self._ask_delete
        self._confirm_scan = confirm_scan or self._ask_scan
        self._save_path = save_path or self._ask_save_path
        self.state = "idle"
        self.report: CleanupReport | None = None
        self.exec_report = None
        self.changed = False  # something was cleaned or restored: the main list must be refreshed
        self.restored = False
        self.action = session.settings.cleanup.action if session.settings.cleanup.action in _ACTIONS else QUARANTINE
        self._selection_done: set[str] = set()
        self._file_items: list[tuple[CleanupCandidate, QTreeWidgetItem]] = []
        self._extra_groups: dict[str, QTreeWidgetItem] = {}
        self._bulk = False
        self._closing = False
        self._scan_count = 0
        self._root_paths = list(roots) if roots is not None else session.cleanup_roots()
        self._root_checked: list[QListWidgetItem] = []
        self.setWindowTitle("Clean Directory")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.resize(1000, 700)
        self.setMinimumSize(760, 520)
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))

        self.worker = CleanupWorker(session)
        self._runner = WorkerThread(self.worker, self, "cleanname-cleanup")
        self.worker.activity.connect(self._on_activity)
        self.worker.progress.connect(self._on_progress)
        self.worker.detected.connect(self._on_detected)
        self.worker.executed.connect(self._on_executed)
        self.worker.restored.connect(self._on_restored)
        self.worker.failed.connect(self._on_failed)

        self._summary_timer = QTimer(self)
        self._summary_timer.setSingleShot(True)
        self._summary_timer.setInterval(0)
        self._summary_timer.timeout.connect(self.refresh_summary)
        self._build()
        self._fill_roots()
        self._set_state("idle")

    # -- construction ------------------------------------------------------------------------
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(style.PAGE_MARGIN, style.PAGE_MARGIN, style.PAGE_MARGIN,
                                  style.PAGE_MARGIN)
        layout.setSpacing(10)
        self.title_label = QLabel("Clean Directory")
        font = self.title_label.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 2)
        self.title_label.setFont(font)
        self.intro_label = QLabel(
            "Finds useless files (system files, web shortcuts, release checks, logs…). Scanning "
            "never changes anything: files only move when you click Clean.")
        self.intro_label.setWordWrap(True)
        self.intro_label.setEnabled(False)

        self.roots_list = QListWidget()
        self.roots_list.setMaximumHeight(min(118, 28 * max(len(self._root_paths), 1) + 10))
        self.roots_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.scan_button = ControlButton("Scan")
        roots_row = QHBoxLayout()
        roots_row.addWidget(self.roots_list, 1)
        side = QVBoxLayout()
        side.addWidget(self.scan_button)
        side.addStretch(1)
        roots_row.addLayout(side)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_progress_page())
        self.stack.addWidget(self._build_tree_page())
        self.stack.addWidget(self._build_report_page())
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        self.footer = QStackedWidget()
        self.footer.addWidget(self._build_select_footer())
        self.footer.addWidget(self._build_report_footer())
        self.footer.setFixedHeight(style.CONTROL_HEIGHT + 4)

        for widget in (self.title_label, self.intro_label):
            layout.addWidget(widget)
        layout.addLayout(roots_row)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.footer)
        self.scan_button.clicked.connect(self.start_detection)

    def _build_progress_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.phase_label = QLabel("Scanning folders…")
        self.path_label = ElidedLabel("")
        self.path_label.setEnabled(False)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.counter_label = QLabel("Folders and files visited: 0")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(MAX_LOG_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        mono.setPointSize(10)
        self.log.setFont(mono)
        for widget in (self.phase_label, self.path_label, self.progress, self.counter_label):
            box.addWidget(widget)
        box.addWidget(self.log, 1)
        return page

    def _build_tree_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        bar = QHBoxLayout()
        self.level1_button = ControlButton("Select Level 1")
        self.level2_button = ControlButton("Select Level 2")
        self.none_button = ControlButton("Select None")
        self.level1_button.setToolTip("Select exactly the level 1 files")
        self.level2_button.setToolTip("Select exactly the level 2 files")
        self.show_protected_check = QCheckBox("Show protected && ignored")
        for widget in (self.level1_button, self.level2_button, self.none_button):
            bar.addWidget(widget)
        bar.addStretch(1)
        bar.addWidget(self.show_protected_check)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(_COLUMNS))
        self.tree.setHeaderLabels(_COLUMNS)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._configure_header(self.tree, 4, (300, 280, None, 190, None))
        style.ThemeWatcher(self.tree, lambda t: style.check_indicator_css(t, "QTreeView"))
        box.addLayout(bar)
        box.addWidget(self.tree, 1)
        self.level1_button.clicked.connect(lambda: self.select_level(1))
        self.level2_button.clicked.connect(lambda: self.select_level(2))
        self.none_button.clicked.connect(self.select_none)
        self.show_protected_check.toggled.connect(self.set_show_protected)
        self.tree.itemChanged.connect(self._on_item_changed)
        return page

    def _build_report_page(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.report_title = QLabel("Cleanup report")
        font = self.report_title.font()
        font.setBold(True)
        self.report_title.setFont(font)
        self.report_tree = QTreeWidget()
        self.report_tree.setColumnCount(len(_REPORT_COLUMNS))
        self.report_tree.setHeaderLabels(_REPORT_COLUMNS)
        self.report_tree.setRootIsDecorated(False)
        self.report_tree.setUniformRowHeights(True)
        self.report_tree.setAlternatingRowColors(True)
        self._configure_header(self.report_tree, 3, (320, None, 110, None))
        self.report_summary = QLabel()
        self.report_summary.setWordWrap(True)
        self.report_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.report_note = QLabel()
        self.report_note.setWordWrap(True)
        box.addWidget(self.report_title)
        box.addWidget(self.report_tree, 1)
        box.addWidget(self.report_summary)
        box.addWidget(self.report_note)
        return page

    @staticmethod
    def _configure_header(tree: QTreeWidget, stretch: int, widths: tuple) -> None:
        header = tree.header()
        header.setStretchLastSection(False)
        for col, width in enumerate(widths):
            if width is None and col != stretch:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
            elif col == stretch:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
                header.resizeSection(col, width)

    def _build_select_footer(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        self.action_control = SegmentedControl(["Quarantine", "Delete permanently"])
        self.action_control.set_current(_ACTIONS.index(self.action))
        self.action_control.selected.connect(lambda i: self.set_action(_ACTIONS[i]))
        self.warning_label = QLabel("Permanent — cannot be undone")
        style.themed_label_color(self.warning_label, lambda t: t.red, " font-weight: 600;")
        self.close_button = ControlButton("Close")
        self.clean_button = ApplyButton("Clean 0 Files")
        self.clean_button.setEnabled(False)
        row.addWidget(self.action_control)
        row.addWidget(self.warning_label)
        row.addStretch(1)
        row.addWidget(self.close_button)
        row.addWidget(self.clean_button)
        self.close_button.clicked.connect(self.reject)
        self.clean_button.clicked.connect(self.clean)
        self.warning_label.setVisible(self.action == DELETE)
        return page

    def _build_report_footer(self) -> QWidget:
        page = QWidget()
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        self.restore_button = ControlButton("Restore")
        self.export_button = ControlButton("Export Report…")
        self.done_button = ApplyButton("Done")
        row.addWidget(self.restore_button)
        row.addWidget(self.export_button)
        row.addStretch(1)
        row.addWidget(self.done_button)
        self.restore_button.clicked.connect(self.restore)
        self.export_button.clicked.connect(self.export_report)
        self.done_button.clicked.connect(self.accept)
        return page

    # -- roots -------------------------------------------------------------------------------
    def _fill_roots(self) -> None:
        self.roots_list.clear()
        for path in self._root_paths:
            item = QListWidgetItem(_home_short(path))
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setToolTip(str(path))
            self.roots_list.addItem(item)
        if not self._root_paths:
            self.roots_list.addItem(QListWidgetItem("No folder yet: add a folder or a shortcut first."))
            self.roots_list.item(0).setFlags(Qt.ItemFlag.NoItemFlags)

    def root_items(self) -> list[QListWidgetItem]:
        return [self.roots_list.item(i) for i in range(self.roots_list.count())
                if self.roots_list.item(i).data(Qt.ItemDataRole.UserRole)]

    def checked_roots(self) -> list[Path]:
        return [Path(i.data(Qt.ItemDataRole.UserRole)) for i in self.root_items()
                if i.checkState() == Qt.CheckState.Checked]

    def _explain_roots(self, report: CleanupReport) -> None:
        """One line under each root that was refused or replaced by its release sub-folders."""
        for item in self.root_items():
            key = item.data(Qt.ItemDataRole.UserRole)
            note = report.root_notes.get(key)
            base = _home_short(Path(key))
            if not note:
                item.setText(base)
                continue
            item.setText(f"{base}\n    {note}")
            if key not in report.expanded_roots and Path(key) not in report.roots:  # refused
                item.setCheckState(Qt.CheckState.Unchecked)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)

    # -- state -------------------------------------------------------------------------------
    def _set_state(self, state: str) -> None:
        was_busy = self.state in ("executing", "restoring")
        self.state = state
        idle_like = state in ("idle", "ready")
        self.scan_button.setEnabled(idle_like and bool(self._root_paths))
        self.roots_list.setEnabled(idle_like)
        self.action_control.setEnabled(state == "ready")
        for button in (self.level1_button, self.level2_button, self.none_button):
            button.setEnabled(state == "ready")
        self.close_button.setEnabled(state != "executing")
        busy = state in ("executing", "restoring")
        self.restore_button.setEnabled(state == "report" and self._can_restore())
        self.export_button.setEnabled(state == "report")
        self.done_button.setEnabled(not busy)
        self._update_clean_button()
        if busy != was_busy:
            self.busy_changed.emit(busy)

    def _can_restore(self) -> bool:
        r = self.report
        return (r is not None and bool(r.batch_id) and not self.restored
                and self.action == QUARANTINE and r.summary()["quarantined"] > 0)

    def _update_clean_button(self) -> None:
        count, _size = self.selection_totals()
        self.clean_button.setText(f"Clean {count} File{'' if count == 1 else 's'}")
        self.clean_button.setEnabled(self.state == "ready" and count > 0)
        self.clean_button.update()

    # -- detection ---------------------------------------------------------------------------
    def start_detection(self) -> None:
        """Run the read-only detection on the checked roots (writes nothing)."""
        if self.state not in ("idle", "ready"):
            return
        roots = self.checked_roots()
        if not roots:
            self.summary_label.setText("Select at least one folder to scan.")
            return
        if not self._confirm_whole_roots(roots):
            return
        self.report = None
        self._clear_tree()
        self.log.clear()
        self._scan_count = 0
        self.counter_label.setText("Folders and files visited: 0")
        self.phase_label.setText("Scanning folders…")
        self.path_label.set_full_text("")
        self.progress.setRange(0, 0)
        self.summary_label.setText("")
        self.stack.setCurrentIndex(_PAGE_PROGRESS)
        self.footer.setCurrentIndex(0)
        self._set_state("detecting")
        self.worker.detect(roots)

    def _confirm_whole_roots(self, roots: list[Path]) -> bool:
        """Ask before scanning a volume root or a protected folder in full; False when declined."""
        settings = self.session.settings
        for root in roots:
            kind = whole_root_kind(root, settings)
            if kind == "volume":
                name = (Path(root) if volume_state.on_volume(root) else Path(root).resolve()).name  # no stat on a volume
                text = (f"{root} is the root of volume {name}. Every sub-folder will be scanned "
                        "(this can take a while on a network volume).")
            elif kind == "protected":
                text = (f"{root} is a protected folder. Every sub-folder will be scanned "
                        "(this can take a while).")
            else:
                continue
            if not self._confirm_scan(text):
                return False
        return True

    def _compact(self, path: str) -> str:
        for root in self.checked_roots():
            prefix = str(root).rstrip("/") + "/"
            if path.startswith(prefix):
                return f"{root.name}/{path[len(prefix):]}"
        return path

    def _on_activity(self, activity: CleanupActivity) -> None:
        if self.state != "detecting":
            return
        if activity.paths:
            self.log.appendPlainText("\n".join(self._compact(p) for p in activity.paths[-MAX_LOG_LINES:]))
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())
        self._scan_count = max(self._scan_count, activity.count)
        self.counter_label.setText(f"Folders and files visited: {activity.count}")
        self.path_label.set_full_text(activity.path)

    def _on_progress(self, done: int, total: int, phase: str) -> None:
        if self.state not in ("detecting", "executing", "restoring"):
            return
        self.phase_label.setText(f"{phase}…" if not total else f"{phase}… {done}/{total}")
        if total > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(min(100, round(100 * done / total)))
        else:
            self.progress.setRange(0, 0)

    def _on_detected(self, report: CleanupReport) -> None:
        self.report = report
        self._explain_roots(report)
        if self._closing:
            self.state = "idle"
            self.reject()
            return
        self._populate_tree()
        self.stack.setCurrentIndex(_PAGE_TREE)
        self._set_state("ready")
        self.refresh_summary()
        if report.cancelled:
            self.summary_label.setText("Cancelled · " + self.summary_label.text())
        elif report.partial:
            self.summary_label.setText("Partial report · " + report.partial_reason)

    def _on_failed(self, message: str) -> None:
        was = self.state
        if self._closing and was == "detecting":
            self.state = "idle"
            self.reject()
            return
        self._show_error(message)
        if was == "detecting":
            self._set_state("idle")
            self.stack.setCurrentIndex(_PAGE_TREE)
        elif was == "executing":
            self._set_state("ready")
            self.stack.setCurrentIndex(_PAGE_TREE)
            self.footer.setCurrentIndex(0)
        elif was == "restoring":
            self._set_state("report")
            self.report_note.setText(message)

    # -- candidate tree ----------------------------------------------------------------------
    def _clear_tree(self) -> None:
        self.tree.clear()
        self._file_items = []
        self._extra_groups = {}

    def _populate_tree(self) -> None:
        report = self.report
        assert report is not None
        settings = self.session.settings
        wanted = view.default_selection(report, settings)
        self._bulk = True
        self.tree.blockSignals(True)
        self._clear_tree()
        dim = QBrush(style.dim_color(self.palette()))
        for lg in view.group_candidates(report):
            level_item = QTreeWidgetItem(self.tree)
            level_item.setFlags(_GROUP_FLAGS)
            level_item.setText(0, f"{lg.title} · {view.plural(len(lg.files), 'file')} · "
                                  f"{view.human_size(lg.size)}")
            level_item.setData(0, Qt.ItemDataRole.UserRole, lg.level)
            level_item.setFirstColumnSpanned(True)
            for cg in lg.categories:
                cat_item = QTreeWidgetItem(level_item)
                cat_item.setFlags(_GROUP_FLAGS)
                cat_item.setText(0, f"{cg.title} · {view.plural(len(cg.files), 'file')} · "
                                    f"{view.human_size(cg.size)}")
                cat_item.setData(0, Qt.ItemDataRole.UserRole, cg.category)
                cat_item.setFirstColumnSpanned(True)
                for cand in cg.items:
                    item = QTreeWidgetItem(cat_item)
                    item.setFlags(_FILE_FLAGS)
                    item.setCheckState(0, Qt.CheckState.Checked if str(cand.path) in wanted
                                       else Qt.CheckState.Unchecked)
                    self._fill_columns(item, cand, view.action_label(cand, self.action))
                    item.setData(0, Qt.ItemDataRole.UserRole, str(cand.path))
                    self._file_items.append((cand, item))
        self._extra_group("protected", "Protected", report.protected, dim, hidden=True)
        self._extra_group("ignored", "Ignored", report.ignored, dim, hidden=True)
        self._extra_group("errors", "Errors", report.errors, None, hidden=False)
        self.tree.expandToDepth(0)
        self.tree.blockSignals(False)
        self._bulk = False
        self.set_show_protected(self.show_protected_check.isChecked())

    def _fill_columns(self, item: QTreeWidgetItem, c: CleanupCandidate, action_text: str) -> None:
        item.setText(0, c.name)
        item.setText(1, view.location(c))
        item.setText(2, "" if c.is_dir else view.human_size(c.size))
        item.setText(3, c.rule)
        item.setText(4, action_text)
        item.setTextAlignment(2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setToolTip(0, str(c.path))

    def _extra_group(self, key: str, title: str, entries: list[CleanupCandidate], dim: QBrush | None,
                     *, hidden: bool) -> None:
        if not entries:
            return
        group = QTreeWidgetItem(self.tree)
        group.setFlags(_PLAIN_FLAGS)
        group.setText(0, f"{title} · {view.plural(len(entries), 'entry').replace('entrys', 'entries')}")
        group.setData(0, Qt.ItemDataRole.UserRole, key)
        group.setFirstColumnSpanned(True)
        for cand in sorted(entries, key=lambda c: str(c.path).casefold()):
            item = QTreeWidgetItem(group)
            item.setFlags(_PLAIN_FLAGS)
            self._fill_columns(item, cand, cand.message)  # the reason takes the Action column
            if not cand.rule:
                item.setText(3, "")
            if dim is not None:
                for col in range(len(_COLUMNS)):
                    item.setForeground(col, dim)
            item.setToolTip(4, cand.message)
        group.setHidden(hidden)
        self._extra_groups[key] = group

    def set_show_protected(self, shown: bool) -> None:
        if self.show_protected_check.isChecked() != shown:
            self.show_protected_check.setChecked(shown)
            return
        for key in ("protected", "ignored"):
            group = self._extra_groups.get(key)
            if group is not None:
                group.setHidden(not shown)

    def level_item(self, level: int) -> QTreeWidgetItem | None:
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top.data(0, Qt.ItemDataRole.UserRole) == level:
                return top
        return None

    def extra_group(self, key: str) -> QTreeWidgetItem | None:
        return self._extra_groups.get(key)

    # -- selection ---------------------------------------------------------------------------
    def selected_paths(self) -> set[str]:
        return {str(c.path) for c, item in self._file_items
                if item.checkState(0) == Qt.CheckState.Checked}

    def selected_candidates(self) -> list[CleanupCandidate]:
        return [c for c, item in self._file_items if item.checkState(0) == Qt.CheckState.Checked]

    def selection_totals(self) -> tuple[int, int]:
        if self.report is None:
            return 0, 0
        return view.selection_totals(self.report, self.selected_paths())

    def _set_checked(self, paths: set[str]) -> None:
        self._bulk = True
        self.tree.blockSignals(True)
        for c, item in self._file_items:
            item.setCheckState(0, Qt.CheckState.Checked if str(c.path) in paths else Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)
        self._bulk = False
        self.refresh_summary()

    def select_level(self, level: int) -> None:
        if self.report is not None:
            self._set_checked(view.level_selection(self.report, self.session.settings, level))

    def select_none(self) -> None:
        self._set_checked(set())

    def _on_item_changed(self, _item: QTreeWidgetItem, column: int) -> None:
        if not self._bulk and column == 0:
            self._summary_timer.start()  # coalesced: a level click changes thousands of items

    def refresh_summary(self) -> None:
        if self.report is None or self.state not in ("ready",):
            self._update_clean_button()
            return
        self.summary_label.setText(view.live_summary(self.report, self.selected_paths()))
        self._update_clean_button()

    def set_action(self, action: str) -> None:
        if action not in _ACTIONS:
            return
        self.action = action
        self.action_control.set_current(_ACTIONS.index(action))
        self.warning_label.setVisible(action == DELETE)
        for cand, item in self._file_items:
            item.setText(4, view.action_label(cand, action))

    # -- cleaning ----------------------------------------------------------------------------
    def clean(self) -> None:
        """Ask for the explicit confirmation, then clean the checked files in the worker."""
        if self.state != "ready" or self.report is None:
            return
        count, size = self.selection_totals()
        if count == 0:
            return
        if self.action == DELETE:
            confirmed = self._confirm_delete(view.confirm_text(count, size, DELETE))
        else:
            confirmed = self._confirm("Move to Quarantine", view.confirm_text(count, size, QUARANTINE))
        if not confirmed:
            return
        if self.report.partial and not self.report.partial_confirmed:
            if not self._confirm("Partial Report", self.report.partial_reason
                                 + "\n\nClean the files found so far anyway?"):
                return
            self.report.partial_confirmed = True
        self._selection_done = self.selected_paths()
        selection = self.selected_candidates()
        self.phase_label.setText("Cleaning…")
        self.path_label.set_full_text("")
        self.progress.setRange(0, 0)
        self.counter_label.setText("")
        self.log.clear()
        self.stack.setCurrentIndex(_PAGE_PROGRESS)
        self._set_state("executing")
        self.worker.execute(self.report, selection, self.action, self.history)

    def _on_executed(self, report: CleanupReport, result) -> None:
        self.report = report
        self.exec_report = result
        self.changed = self.changed or result is not None
        self._build_report()
        self._set_state("report")

    # -- report ------------------------------------------------------------------------------
    def _build_report(self) -> None:
        report = self.report
        assert report is not None
        self.report_tree.clear()
        for cand, status, message in view.report_rows(report, self._selection_done):
            item = QTreeWidgetItem(self.report_tree)
            item.setText(0, cand.name)
            item.setText(1, view.location(cand))
            item.setText(2, status)
            item.setText(3, message)
            item.setToolTip(0, str(cand.path))
            item.setData(0, Qt.ItemDataRole.UserRole, str(cand.path))
        self.report_summary.setText("\n".join(view.report_summary_lines(report, self.action)))
        note = ""
        if self.action == DELETE:
            note = "Deleted files cannot be restored."
        elif report.summary()["quarantined"]:
            note = "Files were moved to quarantine. Restore them with the Restore button or from History."
        self.report_note.setText(note)
        self.summary_label.setText("")
        self.stack.setCurrentIndex(_PAGE_REPORT)
        self.footer.setCurrentIndex(1)
        self.restore_button.setVisible(self.action == QUARANTINE)

    def restore(self) -> None:
        """Undo the whole batch (files return to their original folders)."""
        if self.state != "report" or not self._can_restore():
            return
        self._set_state("restoring")
        self.worker.restore(self.history, self.report.batch_id)

    def _on_restored(self, result) -> None:
        self.restored = True
        self.changed = True
        s = result.summary()
        back = {str(r.target) for r in result.results if r.state.value == "done"}
        for i in range(self.report_tree.topLevelItemCount()):
            row = self.report_tree.topLevelItem(i)
            if row.data(0, Qt.ItemDataRole.UserRole) in back:
                row.setText(2, "restored")
        text = f"Restored {view.plural(s['done'], 'file')}."
        if s["skipped"] or s["failed"]:
            problems = [f"{r.source.name}: {r.message}" for r in result.results
                        if r.state.value in ("failed", "skipped")]
            text += f" {s['skipped'] + s['failed']} could not be restored:\n" + "\n".join(problems[:8])
        self.report_note.setText(text)
        self._set_state("report")

    def export_report(self) -> None:
        if self.report is None:
            return
        name = f"cleanname-cleanup-{self.report.batch_id or 'report'}.json"[:80]
        path = self._save_path(name)
        if not path:
            return
        try:
            view.write_report_json(self.report, path, action=self.action,
                                   mode=self.session.settings.cleanup.mode)
        except OSError as exc:
            self._show_error(f"Could not write the report: {exc}")
            return
        self.report_note.setText(f"Report exported to {path}")

    # -- default dialogs (replaced in tests) -------------------------------------------------
    def _ask(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def _ask_scan(self, text: str) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Scan Everything")
        box.setText(text)
        go = box.addButton("Scan Everything", QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is go

    def _ask_delete(self, text: str) -> bool:
        return TypedConfirmDialog.ask("Delete Permanently", text, self)

    def _ask_save_path(self, default_name: str) -> str:
        path, _ = QFileDialog.getSaveFileName(self, "Export Report", default_name, "JSON (*.json)")
        return path

    def _show_error(self, text: str) -> None:
        QMessageBox.critical(self, "Clean Directory", text)

    # -- closing -----------------------------------------------------------------------------
    def reject(self) -> None:
        if self.state in ("executing", "restoring"):
            return  # a running cleanup is never abandoned half-way
        if self.state == "detecting":
            self._closing = True
            self.worker.cancel()
            return
        super().reject()

    def done(self, result: int) -> None:  # noqa: A003 - Qt API
        if self.state in ("executing", "restoring"):
            return
        self._runner.stop()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.state in ("executing", "restoring"):
            event.ignore()
            return
        self._runner.stop()  # also for a dialog that was never shown (the thread must not outlive it)
        super().closeEvent(event)

    def deleteLater(self) -> None:  # noqa: N802 - Qt API
        # never while the worker thread still runs Python: destroying the widgets then races PySide's garbage
        # collector in that thread (SIGSEGV in SbkObject_tp_traverse); the deletion waits for the thread's end
        if not self._runner.run_when_finished(self._delete_now):
            super().deleteLater()

    def _delete_now(self) -> None:
        super().deleteLater()  # deleteLater twice is harmless
