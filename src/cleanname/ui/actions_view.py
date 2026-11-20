"""Actions view: everything pending beyond renaming in place, grouped by category (presentation only)."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QStackedLayout,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.core.structural import ActionCategory, StructuralAction
from cleanname.ui import style
from cleanname.ui.widgets import ControlButton, StyledComboBox

ALL_TEXT = "All shortcuts"
DROPS_TEXT = "Dropped items"
EMPTY_TEXT = "No pending actions"
FINDER_TEXT = "Show in Finder"
SELECT_TEXT = "Select"
COLUMNS = ("Action", "Media", "Folder")
_ACTION_ROLE = Qt.ItemDataRole.UserRole


class ActionsView(QWidget):
    """Shortcut filter on top, then a tree: category > media > action (Action | Media | Folder)."""

    filter_changed = Signal(object)  # str path of a shortcut, or None for All
    reveal_requested = Signal(object)  # Path
    select_requested = Signal(object)  # list[str] of item ids

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._shown: list[StructuralAction] | None = None  # None: nothing shown yet
        box = QVBoxLayout(self)
        box.setContentsMargins(style.PAGE_MARGIN, 12, style.PAGE_MARGIN, 12)
        box.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(QLabel("Shortcut"))
        self.filter_combo = StyledComboBox()
        self.filter_combo.addItem(ALL_TEXT, None)
        self.filter_combo.activated.connect(self._on_activated)  # user choices only: no signal loop
        top.addWidget(self.filter_combo)
        top.addStretch(1)
        self.finder_button = ControlButton(FINDER_TEXT)
        self.select_button = ControlButton(SELECT_TEXT)
        top.addWidget(self.finder_button)
        top.addWidget(self.select_button)
        box.addLayout(top)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(COLUMNS))
        self.tree.setHeaderLabels(list(COLUMNS))
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.setFrameShape(QTreeWidget.Shape.NoFrame)
        self.tree.setColumnWidth(0, 460)
        self.tree.setColumnWidth(1, 220)
        self.tree.customContextMenuRequested.connect(self._show_menu)
        self.tree.itemDoubleClicked.connect(lambda item, _c: self._select(item))
        self.tree.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.empty_label = QLabel(EMPTY_TEXT)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = self.empty_label.font()
        font.setPointSize(font.pointSize() + 4)
        self.empty_label.setFont(font)
        holder = QWidget()
        self._stack = QStackedLayout(holder)
        self._stack.addWidget(self.tree)
        self._stack.addWidget(self.empty_label)
        box.addWidget(holder, 1)
        self.finder_button.clicked.connect(lambda: self._reveal(self.tree.currentItem()))
        self.select_button.clicked.connect(lambda: self._select(self.tree.currentItem()))
        style.ThemeHook(self, lambda t: (
            style.apply_window_background(self, t),
            self.empty_label.setStyleSheet(f"color: {style.css(t.dim)};"),
            self.tree.setStyleSheet("QTreeWidget { background: transparent; }")))
        self._update_buttons()

    # -- filter --------------------------------------------------------------------------------
    def set_shortcuts(self, paths: list[str]) -> None:
        """One entry per shortcut (same names as the sidebar); the current filter is kept."""
        current = self.filter_path()
        drops = self._drops_index() >= 0
        self.filter_combo.blockSignals(True)
        try:
            self.filter_combo.clear()
            self.filter_combo.addItem(ALL_TEXT, None)
            for path in paths:
                self.filter_combo.addItem(Path(path).name or path, path)
            if drops:
                self.filter_combo.addItem(DROPS_TEXT, "\x00drops")
        finally:
            self.filter_combo.blockSignals(False)
        self.set_filter(current)

    def _drops_index(self) -> int:
        return self.filter_combo.findData("\x00drops")

    def filter_path(self) -> str | None:
        data = self.filter_combo.currentData()
        return None if data == "\x00drops" else data

    def set_filter(self, path: str | None, *, drops: bool = False) -> None:
        """Show a filter without emitting ``filter_changed`` (``drops``: the Drop source, not choosable)."""
        self.filter_combo.blockSignals(True)
        try:
            index = self._drops_index()
            if drops and index < 0:
                self.filter_combo.addItem(DROPS_TEXT, "\x00drops")
            elif not drops and index >= 0:
                self.filter_combo.removeItem(index)
            self.filter_combo.setEnabled(not drops)
            target = self._drops_index() if drops else self.filter_combo.findData(path)
            self.filter_combo.setCurrentIndex(max(target, 0))
        finally:
            self.filter_combo.blockSignals(False)

    def _on_activated(self, index: int) -> None:
        self.filter_changed.emit(self.filter_combo.itemData(index))

    # -- content -------------------------------------------------------------------------------
    def set_actions(self, actions: list[StructuralAction]) -> None:
        if self._shown is not None and actions == self._shown:
            return  # unchanged: keep the selection and the scroll position
        self._shown = list(actions)
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.clear()
            by_category: dict[ActionCategory, dict[str, list[StructuralAction]]] = defaultdict(dict)
            for action in actions:
                by_category[action.category].setdefault(action.media, []).append(action)
            bold = QFont(self.tree.font())
            bold.setBold(True)
            for category in ActionCategory:
                medias = by_category.get(category)
                if not medias:
                    continue
                total = sum(len(v) for v in medias.values())
                top = QTreeWidgetItem([f"{category.value} ({total})"])
                top.setFont(0, bold)
                top.setFlags(Qt.ItemFlag.ItemIsEnabled)
                self.tree.addTopLevelItem(top)
                for media, group in medias.items():
                    row = QTreeWidgetItem([media])
                    row.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    top.addChild(row)
                    for action in group:
                        leaf = QTreeWidgetItem([action.text, media, str(action.reveal.parent)])
                        leaf.setData(0, _ACTION_ROLE, action)
                        leaf.setToolTip(0, action.text)
                        leaf.setToolTip(2, str(action.reveal))
                        row.addChild(leaf)
                top.setExpanded(True)
                for i in range(top.childCount()):
                    top.child(i).setExpanded(True)
        finally:
            self.tree.setUpdatesEnabled(True)
        self._stack.setCurrentWidget(self.tree if actions else self.empty_label)
        self._update_buttons()

    def action_count(self) -> int:
        return sum(1 for _ in self._leaves())

    def _leaves(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                media = top.child(j)
                for k in range(media.childCount()):
                    yield media.child(k)

    # -- row actions ---------------------------------------------------------------------------
    @staticmethod
    def _action_of(item: QTreeWidgetItem | None) -> StructuralAction | None:
        return item.data(0, _ACTION_ROLE) if item is not None else None

    def _update_buttons(self) -> None:
        action = self._action_of(self.tree.currentItem())
        self.finder_button.setEnabled(action is not None)
        self.select_button.setEnabled(action is not None and bool(action.item_ids))

    def _reveal(self, item: QTreeWidgetItem | None) -> None:
        action = self._action_of(item)
        if action is not None:
            self.reveal_requested.emit(Path(action.reveal))

    def _select(self, item: QTreeWidgetItem | None) -> None:
        action = self._action_of(item)
        if action is not None and action.item_ids:
            self.select_requested.emit(list(action.item_ids))

    def _show_menu(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if self._action_of(item) is None:
            return
        menu = QMenu(self)
        menu.addAction(FINDER_TEXT, lambda: self._reveal(item))
        menu.addAction(SELECT_TEXT, lambda: self._select(item))
        menu.exec(self.tree.viewport().mapToGlobal(pos))
