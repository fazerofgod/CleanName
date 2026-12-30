"""Actions view: everything to do, one tab per category, fixed one by one or all at once (presentation only)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QStackedLayout,
    QTabBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.core.structural import ActionCategory, StructuralAction
from cleanname.ui import style
from cleanname.ui.structural_banner import PendingActionsBanner
from cleanname.ui.widgets import ControlButton, StyledComboBox

ALL_TEXT = "All shortcuts"
DROPS_TEXT = "Dropped items"
EMPTY_TEXT = "No pending actions"
FINDER_TEXT = "Show in Finder"
SELECT_TEXT = "Select"
FIX_TEXT = "Fix"
FIX_ALL_TEXT = "Fix All"
TURN_ON_TEXT = "Turn On"
COLUMNS = ("Action", "Folder", "")
_FIX_COLUMN = 2
_ACTIONS_ROLE = Qt.ItemDataRole.UserRole  # list[StructuralAction]: one for a row, all of them for its group
#: what each tab is about: the problem, then what Fix does
EXPLANATIONS = {
    ActionCategory.ALERTS: "These items cannot be renamed as they are. Fix gives another name to the files that clash "
                           "or reads the folder again; no file is touched. Rows without Fix need you: they say what to do.",
    ActionCategory.COLLECTIONS: "These films belong to the same saga. Fix moves them together into one "
                                "“… Collection” folder.",
    ActionCategory.RENAMES: "These names do not follow your naming format. Fix renames them where they are.",
    ActionCategory.SEASON_PACKS: "These season folders lie outside the folder of their series. Fix moves each one "
                                 "into it.",
    ActionCategory.MOVES: "These files are not in the folder of their film or season. Fix moves them there.",
    ActionCategory.MERGES: "The folder of these films or series already exists. Fix adds the new files to it; "
                           "nothing is overwritten.",
    ActionCategory.FOLDERS: "These films or series have no folder yet. Fix creates it and moves their files into it.",
    ActionCategory.EXTRAS: "These trailers and bonuses are not where Plex looks for them. Fix moves them next to "
                           "their film or series.",
    ActionCategory.SUBTITLES: "These subtitles are separated from their video. Fix moves both to the same folder.",
    ActionCategory.REVIEW: "CleanName is not sure about these names. Check them first (Select, then F2 to correct one). "
                           "Fix accepts the proposed name.",
}
NO_COLLECTION = "No films to group: CleanName found no saga with several films that are still apart."
COLLECTIONS_OFF = "Grouping films by collection is turned off."


class ActionsView(QWidget):
    """Shortcut filter, tabs (one per category), what the tab is about with Fix All, then a tree: media > action."""

    filter_changed = Signal(object)  # str path of a shortcut, or None for All
    reveal_requested = Signal(object)  # Path
    select_requested = Signal(object)  # list[str] of item ids
    fix_requested = Signal(object, bool)  # list[StructuralAction] of one category, True: the whole tab
    collections_requested = Signal()  # turn the grouping of films on

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._shown: list[StructuralAction] | None = None  # None: nothing shown yet
        self._grouping = True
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
        self.fix_button = ControlButton(FIX_TEXT)
        for button in (self.finder_button, self.select_button, self.fix_button):
            top.addWidget(button)
        box.addLayout(top)
        self.tabs = QTabBar()
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setAccessibleName("Kind of action")
        self.tabs.currentChanged.connect(lambda _i: self._show_tab())
        box.addWidget(self.tabs)
        self.banner = PendingActionsBanner()
        self.banner.tint = "accent"
        self.banner.layout().setContentsMargins(0, 0, 0, 0)
        self.banner.label.setWordWrap(True)
        self.banner.review_button.hide()
        self.fix_all_button = ControlButton(FIX_ALL_TEXT)
        self.banner.frame.layout().addWidget(self.fix_all_button)
        self.banner.show()
        box.addWidget(self.banner)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(COLUMNS))
        self.tree.setHeaderLabels(list(COLUMNS))
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.setFrameShape(QTreeWidget.Shape.NoFrame)
        head = self.tree.header()
        head.setStretchLastSection(False)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(_FIX_COLUMN, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(1, 260)
        self.tree.setColumnWidth(_FIX_COLUMN, 64)
        self.tree.customContextMenuRequested.connect(self._show_menu)
        self.tree.itemDoubleClicked.connect(lambda item, c: c != _FIX_COLUMN and self._select(item))
        self.tree.itemClicked.connect(lambda item, c: c == _FIX_COLUMN and self._fix(item))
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
        self.fix_button.clicked.connect(lambda: self._fix(self.tree.currentItem()))
        self.fix_all_button.clicked.connect(self._fix_all)
        style.ThemeHook(self, lambda t: (
            style.apply_window_background(self, t),
            self.empty_label.setStyleSheet(f"color: {style.css(t.dim)};"),
            self.tree.setStyleSheet("QTreeWidget { background: transparent; "
                                    f"alternate-background-color: {style.css(t.row_alt)}; }}"),
            self.tabs.setStyleSheet(
                f"QTabBar::tab {{ padding: 7px 14px; margin-right: 4px; border-radius: 8px; color: {style.css(t.dim)}; }}"
                f"QTabBar::tab:hover {{ color: {style.css(t.text)}; }}"
                f"QTabBar::tab:selected {{ background: {style.css(style.blend(t.window, t.accent, 0.18))}; "
                f"color: {style.css(t.text)}; }}")))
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
        current = self.category()
        counts = Counter(a.category for a in actions)
        shown = [c for c in ActionCategory if counts[c] or c is ActionCategory.COLLECTIONS]
        if current not in shown or not counts[current]:
            current = next((c for c in shown if counts[c]), ActionCategory.COLLECTIONS)
        self.tabs.blockSignals(True)
        try:
            while self.tabs.count():
                self.tabs.removeTab(0)
            for category in shown:
                self.tabs.setTabData(self.tabs.addTab(f"{category.value} ({counts[category]})"), category)
            self.tabs.setCurrentIndex(shown.index(current))
        finally:
            self.tabs.blockSignals(False)
        self._show_tab()

    def category(self) -> ActionCategory | None:
        """The category of the open tab."""
        data = self.tabs.tabData(self.tabs.currentIndex())
        return ActionCategory(data) if data else None

    def show_category(self, category: ActionCategory) -> None:
        for index in range(self.tabs.count()):
            if self.tabs.tabData(index) == category:
                self.tabs.setCurrentIndex(index)

    def set_grouping(self, on: bool) -> None:
        """Is the grouping of films by collection on in the settings?"""
        if on != self._grouping:
            self._grouping = on
            self._update_banner()

    def tab_actions(self) -> list[StructuralAction]:
        category = self.category()
        return [a for a in self._shown or [] if a.category is category]

    def _show_tab(self) -> None:
        """List the actions of the open tab only (a library may have thousands of names to change)."""
        medias: dict[str, list[StructuralAction]] = {}
        for action in self.tab_actions():
            medias.setdefault(action.media, []).append(action)
        medium = QFont(self.tree.font())
        medium.setWeight(QFont.Weight.Medium)
        accent = style.current_theme().accent
        height = QSize(0, style.ROW_HEIGHT)

        def row(texts: list[str], actions: list[StructuralAction]) -> QTreeWidgetItem:
            fixable = any(a.fixable for a in actions)
            item = QTreeWidgetItem([*texts, FIX_TEXT if fixable else ""])
            item.setData(0, _ACTIONS_ROLE, actions)
            item.setSizeHint(0, height)
            item.setForeground(_FIX_COLUMN, accent)
            return item

        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.clear()
            groups = []
            for media, actions in medias.items():
                group = row([f"{media} ({len(actions)})", ""], actions)
                group.setFont(0, medium)
                for action in actions:
                    text = " ".join(filter(None, (action.text, action.hint)))
                    leaf = row([text, str(action.reveal.parent)], [action])
                    leaf.setToolTip(0, text)
                    leaf.setToolTip(1, str(action.reveal))
                    group.addChild(leaf)
                groups.append(group)
            self.tree.addTopLevelItems(groups)
            self.tree.expandAll()
        finally:
            self.tree.setUpdatesEnabled(True)
        self._stack.setCurrentWidget(self.tree if medias else self.empty_label)
        self._update_banner()
        self._update_buttons()

    def _update_banner(self) -> None:
        category, actions = self.category(), self.tab_actions()
        off = category is ActionCategory.COLLECTIONS and not self._grouping
        self.banner.label.setText(COLLECTIONS_OFF if off else NO_COLLECTION if not actions
                                  else EXPLANATIONS[category])
        self.fix_all_button.setText(TURN_ON_TEXT if off else FIX_ALL_TEXT)
        self.fix_all_button.updateGeometry()
        self.fix_all_button.setVisible(off or any(a.fixable for a in actions))

    def action_count(self) -> int:
        return len(self._shown or [])

    # -- row actions ---------------------------------------------------------------------------
    @staticmethod
    def _actions_of(item: QTreeWidgetItem | None) -> list[StructuralAction]:
        return (item.data(0, _ACTIONS_ROLE) or []) if item is not None else []

    def _update_buttons(self) -> None:
        actions = self._actions_of(self.tree.currentItem())
        self.finder_button.setEnabled(bool(actions))
        self.select_button.setEnabled(any(a.item_ids for a in actions))
        self.fix_button.setEnabled(any(a.fixable for a in actions))

    def _reveal(self, item: QTreeWidgetItem | None) -> None:
        for action in self._actions_of(item)[:1]:
            self.reveal_requested.emit(Path(action.reveal))

    def _select(self, item: QTreeWidgetItem | None) -> None:
        ids = [i for a in self._actions_of(item) for i in a.item_ids]
        if ids:
            self.select_requested.emit(ids)

    def _fix(self, item: QTreeWidgetItem | None) -> None:
        actions = [a for a in self._actions_of(item) if a.fixable]
        if actions:
            self.fix_requested.emit(actions, False)

    def _fix_all(self) -> None:
        if self.category() is ActionCategory.COLLECTIONS and not self._grouping:
            self.collections_requested.emit()
            return
        self.fix_requested.emit([a for a in self.tab_actions() if a.fixable], True)

    def _show_menu(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        actions = self._actions_of(item)
        if not actions:
            return
        menu = QMenu(self)
        if any(a.fixable for a in actions):
            menu.addAction(FIX_TEXT, lambda: self._fix(item))
        menu.addAction(FINDER_TEXT, lambda: self._reveal(item))
        menu.addAction(SELECT_TEXT, lambda: self._select(item))
        menu.exec(self.tree.viewport().mapToGlobal(pos))
