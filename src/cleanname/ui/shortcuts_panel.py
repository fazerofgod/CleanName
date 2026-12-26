"""Side panel listing the saved folders ("Shortcuts"); presentation only."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QPersistentModelIndex, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from cleanname.core import volume_state
from cleanname.ui import style
from cleanname.ui.table_model import file_icon
from cleanname.ui.widgets import ControlButton, SegmentedControl

PathRole = Qt.ItemDataRole.UserRole + 1
BadgeRole = Qt.ItemDataRole.UserRole + 2
MissingRole = Qt.ItemDataRole.UserRole + 3
AllRole = Qt.ItemDataRole.UserRole + 4
DropRole = Qt.ItemDataRole.UserRole + 5
ALL_LABEL = "All shortcuts"
DROP_LABEL = "Drop Files or Folders"
SOURCE_DROPS = "drops"
SOURCE_ALL = "all"
SOURCE_SHORTCUT = "shortcut"
Source = tuple[str, str | None]  # ("drops", None), ("all", None) or ("shortcut", path)
_ROW_HEIGHT = 32
_REFRESH_SIZE = 16
_REFRESH_SLOT = 22  # width reserved at the right of a shortcut row
REFRESH_TOOLTIP = "Refresh this shortcut"


CHECK_TEXT = "✓"


def badge_text(count: int) -> str:
    return str(count)


class _ShortcutDelegate(QStyledItemDelegate):
    """Rounded row (accent gradient when selected), folder icon, name and the verification result.

    Result: a gradient pill with the count to rename, a green check when nothing is to be renamed,
    an orange "offline" pill when the folder is unreachable; nothing for a shortcut never verified.
    """

    @staticmethod
    def refresh_rect(row: QRect) -> QRect:
        """Click zone of the refresh icon of a shortcut row (right edge of the row)."""
        r = QRectF(row).adjusted(2, 2, -2, -2)
        return QRect(int(r.right() - 8 - _REFRESH_SIZE), int(r.center().y() - _REFRESH_SIZE / 2),
                     _REFRESH_SIZE, _REFRESH_SIZE)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        theme = style.current_theme()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        missing = bool(index.data(MissingRole))
        count = index.data(BadgeRole)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = QRectF(option.rect).adjusted(2, 2, -2, -2)
        if selected:
            style.paint_selection(painter, row, theme, 8)
        fg = QColor("#ffffff") if selected else (theme.dim if missing else theme.text)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        left = row.left() + 8
        if index.data(DropRole):
            style.paint_drop_icon(painter, QRectF(left, row.center().y() - 8, 18, 16),
                                  QColor("#ffffff") if selected else theme.text)
        elif isinstance(icon, QIcon):
            mode = QIcon.Mode.Disabled if missing and not selected else QIcon.Mode.Normal
            icon.paint(painter, QRect(int(left), int(row.center().y()) - 9, 18, 18), mode=mode)
        left += 26
        right = row.right() - 8
        if index.data(PathRole) and not missing:  # shortcut row: refresh icon, hover or selected
            if selected or bool(option.state & QStyle.StateFlag.State_MouseOver):
                tint = QColor("#ffffff") if selected else theme.dim
                if not getattr(self.parent(), "refresh_enabled", True):
                    tint = QColor(tint)
                    tint.setAlphaF(0.4)
                style.paint_refresh_icon(painter, QRectF(self.refresh_rect(option.rect)), tint)
            right -= _REFRESH_SLOT
        small = QFont(option.font)
        small.setPointSizeF(max(option.font.pointSizeF() - 1.5, 8))
        small.setWeight(QFont.Weight.DemiBold)
        painter.setFont(small)
        metrics = painter.fontMetrics()
        if missing or count is not None:
            if missing:
                text, top, bottom, ink = "offline", theme.orange.lighter(112), theme.orange, QColor("#ffffff")
            elif int(count) > 0:
                text, ink = badge_text(int(count)), QColor("#ffffff")
                top, bottom = (QColor("#ffffff"), QColor("#E8F0FF")) if selected else theme.apply
                ink = theme.accent if selected else ink
            else:
                text, top, bottom, ink = CHECK_TEXT, QColor(), QColor(), QColor("#ffffff") if selected else theme.green
            width = max(metrics.horizontalAdvance(text) + 14, 22)
            height = metrics.height() + 2
            badge = QRectF(right - width, row.center().y() - height / 2, width, height)
            if top.isValid():
                style.paint_pill(painter, badge, top, bottom)
            painter.setPen(ink)
            painter.drawText(badge, int(Qt.AlignmentFlag.AlignCenter), text)
            right -= width + 8
        painter.setFont(option.font)
        painter.setPen(fg)
        name = painter.fontMetrics().elidedText(str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
                                                Qt.TextElideMode.ElideMiddle, max(int(right - left), 10))
        painter.drawText(QRectF(left, row.top(), max(right - left, 10), row.height()),
                         int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), name)
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        return QSize(option.rect.width(), _ROW_HEIGHT)


class _ShortcutList(QListWidget):
    """Shortcut list: the refresh icon of a row is its own click zone (the selection is untouched)."""

    refresh_clicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.refresh_enabled = True
        self._armed: str | None = None
        self.setMouseTracking(True)  # hover shows the icon

    def _refresh_hit(self, pos: QPoint) -> str | None:
        item = self.itemAt(pos)
        if item is None or not item.data(PathRole) or item.data(MissingRole):
            return None
        rect = _ShortcutDelegate.refresh_rect(self.visualItemRect(item))
        return item.data(PathRole) if rect.adjusted(-3, -3, 3, 3).contains(pos) else None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._refresh_hit(event.position().toPoint()):
            self._armed = self._refresh_hit(event.position().toPoint())
            event.accept()
            return
        self._armed = None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        armed, self._armed = self._armed, None
        if armed is not None:
            event.accept()
            if self._refresh_hit(event.position().toPoint()) == armed and self.refresh_enabled:
                self.refresh_clicked.emit(armed)
            return
        super().mouseReleaseEvent(event)

    def viewportEvent(self, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.ToolTip and self._refresh_hit(event.pos()):
            QToolTip.showText(event.globalPos(), REFRESH_TOOLTIP, self.viewport())
            return True
        return super().viewportEvent(event)


class _Box(QFrame):
    """Group box: 1 px rounded border in the theme separator colour, painted (no stylesheet)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(8, 8, 8, 8)
        self.body.setSpacing(6)
        style.ThemeHook(self, lambda _t: None)  # repaints on a light/dark switch

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(style.current_theme().separator, 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        p.end()


class ShortcutsPanel(QWidget):
    """Source list: Drop Files or Folders, then the bookmarked folders ("Shortcuts", with All) with
    add/remove buttons and Verify All; accepts dropped folders. One source is selected at a time."""

    add_requested = Signal()
    remove_requested = Signal(list)  # paths of the selected shortcuts
    verify_requested = Signal(list)  # paths to verify (empty: all)
    folders_dropped = Signal(list)  # list[Path]
    shortcut_selected = Signal(object)  # the selected source: ("drops", None), ("all", None), ("shortcut", path)
    refresh_requested = Signal(str)  # click on the refresh icon of a shortcut
    reveal_requested = Signal(str)
    clean_requested = Signal(str)
    reconnect_requested = Signal(str)  # mount the (offline) network volume again

    def __init__(self, view_labels: list[str] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._enabled = True
        self._source: Source | None = None
        self._syncing = False
        self.setAcceptDrops(True)
        self.setMinimumWidth(210)
        layout = QVBoxLayout(self)
        style.compact(layout, style.PANEL_MARGIN)
        layout.setSpacing(10)
        self.segmented = SegmentedControl(view_labels or [])  # the views selector, wired by the window
        layout.addWidget(self.segmented)
        drop_box, shortcuts_box = _Box(), _Box()
        drop_box.body.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(drop_box)
        layout.addWidget(shortcuts_box, 1)
        self.drop_list = QListWidget()
        self.drop_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.drop_list.setItemDelegate(_ShortcutDelegate(self.drop_list))
        self.drop_list.setFrameShape(QListWidget.Shape.NoFrame)
        self.drop_list.setFixedHeight(_ROW_HEIGHT + 6)
        self.drop_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.drop_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        drop_item = QListWidgetItem(DROP_LABEL)
        drop_item.setData(DropRole, True)
        drop_item.setToolTip("Files and folders you dropped or added: they are listed here, not in a shortcut")
        self.drop_list.addItem(drop_item)
        drop_box.body.addWidget(self.drop_list)
        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel("Shortcuts")
        font = title.font()
        font.setWeight(QFont.Weight.DemiBold)
        title.setFont(font)
        header.addWidget(title)
        header.addStretch(1)
        self.add_button = ControlButton(glyph="plus", size=28)
        self.add_button.setToolTip("Add a folder")
        self.remove_button = ControlButton(glyph="minus", size=28)
        self.remove_button.setToolTip("Remove the selected shortcut")
        for button in (self.add_button, self.remove_button):
            header.addWidget(button)
        shortcuts_box.body.addLayout(header)
        self.list = _ShortcutList()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setItemDelegate(_ShortcutDelegate(self.list))
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        shortcuts_box.body.addWidget(self.list, 1)
        self.verify_button = ControlButton("Refresh")
        self.verify_button.setToolTip("Scan every shortcut (⌘R)")
        shortcuts_box.body.addWidget(self.verify_button)

        self.add_button.clicked.connect(self.add_requested)
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self.selected_paths()))
        self.verify_button.clicked.connect(lambda: self.verify_requested.emit([]))
        self.list.refresh_clicked.connect(self.refresh_requested)
        self.list.currentItemChanged.connect(self._on_current_changed)
        self.drop_list.itemSelectionChanged.connect(self._on_drop_selection_changed)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self.list.customContextMenuRequested.connect(self._show_context_menu)
        for widget in (self.list, self.drop_list):
            style.ThemeWatcher(widget, lambda _t: "QListWidget { background: transparent; border: none; outline: 0; }")
        self._update_buttons()

    # -- content -----------------------------------------------------------------------------
    def set_bookmarks(self, paths: list[str], badges: dict[str, int] | None = None,
                      missing: set[str] | None = None, tooltips: dict[str, str] | None = None) -> None:
        """``badges``: result of the last verification per shortcut (count to rename; 0: nothing to
        rename; absent: never verified). ``tooltips``: text shown for each shortcut."""
        badges = badges or {}
        missing = missing or set()
        tooltips = tooltips or {}
        folder_icon = file_icon(Path("/"), True)
        alert = self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
        previous = self._source
        old_order = self.paths()  # before the list is rebuilt
        verified = [badges[p] for p in paths if p in badges and p not in missing]
        self.list.blockSignals(True)
        try:
            self.list.clear()
            head = QListWidgetItem(ALL_LABEL)
            head.setData(AllRole, True)
            head.setData(BadgeRole, sum(verified) if verified else None)
            head.setData(MissingRole, False)
            head.setIcon(folder_icon)
            head.setToolTip("Every shortcut")
            head.setData(Qt.ItemDataRole.AccessibleTextRole, ALL_LABEL)
            self.list.addItem(head)
            for path in paths:
                item = QListWidgetItem(Path(path).name or path)
                item.setData(PathRole, path)
                item.setData(BadgeRole, badges.get(path))
                item.setData(MissingRole, path in missing)
                item.setIcon(alert if path in missing else folder_icon)
                item.setToolTip(tooltips.get(path) or (f"{path} (offline)" if path in missing else path))
                item.setData(Qt.ItemDataRole.AccessibleTextRole, item.text())
                item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, "offline" if path in missing else
                             (f"{badges[path]} to rename" if badges.get(path) else ""))
                self.list.addItem(item)
        finally:
            self.list.blockSignals(False)
        removed = previous is not None and previous[0] == SOURCE_SHORTCUT and previous[1] not in paths
        wanted = self._neighbour_after_removal(previous[1], old_order, paths) if removed else (
            previous if previous is not None else (SOURCE_DROPS, None))
        if removed and not paths:  # the last shortcut left: nothing selected nor focused, the empty state shows
            self._syncing = True
            try:
                for widget in (self.list, self.drop_list):
                    widget.setCurrentRow(-1)
                    widget.clearSelection()
            finally:
                self._syncing = False
            self._source = wanted
        else:
            self._select(wanted, emit=False)
        self._update_buttons()
        if removed and paths:  # the keyboard stays in the list, on the shortcut that took the place of the removed one
            self.list.setFocus()
        if self._source != previous:
            self.shortcut_selected.emit(self._source)

    @staticmethod
    def _neighbour_after_removal(gone: str | None, old_order: list[str], paths: list[str]) -> Source:
        """The shortcut to select once ``gone`` has left: the nearest remaining one above it in the old
        order, else the nearest below; with none left, (SOURCE_DROPS, None) = nothing selected (the empty
        state shows; the caller never highlights nor focuses the drops entry)."""
        remaining = set(paths)
        if gone in old_order:
            at = old_order.index(gone)
            for candidate in (*reversed(old_order[:at]), *old_order[at + 1:]):
                if candidate in remaining:
                    return (SOURCE_SHORTCUT, candidate)
        return (SOURCE_SHORTCUT, paths[0]) if paths else (SOURCE_DROPS, None)

    def paths(self) -> list[str]:
        return [self.list.item(r).data(PathRole) for r in range(self.list.count())
                if self.list.item(r).data(PathRole)]

    def selected_source(self) -> Source:
        """The selected source (Drop Files or Folders until something else is chosen)."""
        return self._source or (SOURCE_DROPS, None)

    def selected_path(self) -> str | None:
        """The selected shortcut, or None when a source other than a single shortcut is selected."""
        kind, path = self.selected_source()
        return path if kind == SOURCE_SHORTCUT else None

    def selected_paths(self) -> list[str]:
        path = self.selected_path()
        return [path] if path else []

    def select_path(self, path: str | None) -> None:
        """Select a shortcut (None: All shortcuts); ``shortcut_selected`` is emitted when it changes."""
        self.select_source((SOURCE_ALL, None) if path is None else (SOURCE_SHORTCUT, path))

    def select_source(self, source: Source) -> None:
        """Select a source; ``shortcut_selected`` is emitted when it changes."""
        self._select(source, emit=True)

    def _select(self, source: Source, *, emit: bool) -> None:
        previous = self._source
        kind, path = source
        row = -1
        if kind == SOURCE_ALL:
            row = 0
        elif kind == SOURCE_SHORTCUT:
            row = next((r for r in range(self.list.count()) if self.list.item(r).data(PathRole) == path), -1)
            if row < 0:
                kind, path, row = SOURCE_ALL, None, 0
        self._syncing = True
        try:
            if kind == SOURCE_DROPS:
                self.list.setCurrentRow(-1)
                self.list.clearSelection()
                self.drop_list.setCurrentRow(0)
            else:
                self.drop_list.setCurrentRow(-1)
                self.drop_list.clearSelection()
                self.list.setCurrentRow(row)
        finally:
            self._syncing = False
        self._source = (kind, path)
        self._update_buttons()
        if emit and self._source != previous:
            self.shortcut_selected.emit(self._source)

    def follow_move(self, old: str, new: str) -> None:
        """A shortcut folder was renamed or moved: the selection follows it."""
        if self._source == (SOURCE_SHORTCUT, old):
            self._source = (SOURCE_SHORTCUT, new)

    def _on_current_changed(self, current: QListWidgetItem | None, _previous) -> None:
        if self._syncing or current is None:
            return
        path = current.data(PathRole)
        self._select((SOURCE_SHORTCUT, path) if path else (SOURCE_ALL, None), emit=True)

    def _on_drop_selection_changed(self) -> None:
        # selection, not "current": a focus-in gives the list a current row without selecting it
        if not self._syncing and self.drop_list.selectedItems():
            self._select((SOURCE_DROPS, None), emit=True)

    def context_menu(self, path: str) -> QMenu:
        """The menu of a shortcut (actions are disabled while a task runs)."""
        menu = QMenu(self)
        entries = [("Reconnect", lambda: self.reconnect_requested.emit(path))] if self.is_missing(path) else []
        entries += [("Refresh This Shortcut", lambda: self.verify_requested.emit([path])),
                   ("Reveal in Finder", lambda: self.reveal_requested.emit(path)),
                   ("Clean This Folder…", lambda: self.clean_requested.emit(path)),
                   None,
                   ("Remove Shortcut", lambda: self.remove_requested.emit([path]))]
        for entry in entries:
            if entry is None:
                menu.addSeparator()
                continue
            action = menu.addAction(entry[0])
            action.triggered.connect(entry[1])
            action.setEnabled(self._enabled or entry[0] in ("Reveal in Finder", "Reconnect"))
        return menu

    def _show_context_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        path = item.data(PathRole) if item is not None else None
        if not path:
            return
        self.list.setCurrentItem(item)
        self.context_menu(path).exec(self.list.viewport().mapToGlobal(pos))

    def is_missing(self, path: str) -> bool:
        return any(self.list.item(r).data(PathRole) == path and self.list.item(r).data(MissingRole)
                   for r in range(self.list.count()))

    def badge_of(self, path: str) -> int | None:
        for row in range(self.list.count()):
            if self.list.item(row).data(PathRole) == path:
                return self.list.item(row).data(BadgeRole)
        return None

    def set_enabled_actions(self, enabled: bool) -> None:
        """Buttons follow the busy state of the window (Verify needs at least one shortcut)."""
        self._enabled = enabled
        self.list.refresh_enabled = enabled
        self.list.viewport().update()
        self._update_buttons()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        p.fillRect(self.rect(), t.sidebar)
        p.setPen(QPen(t.separator, 1))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())
        p.end()

    def _update_buttons(self) -> None:
        enabled = self._enabled
        self.add_button.setEnabled(enabled)
        self.remove_button.setEnabled(enabled and self.selected_path() is not None)
        self.verify_button.setEnabled(enabled and self.list.count() > 1)

    # -- drag and drop -----------------------------------------------------------------------
    @staticmethod
    def _dropped_folders(mime) -> list[Path]:
        if not mime.hasUrls():
            return []
        paths = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        return [p for p in paths if volume_state.ui_is_dir(p)]  # on a volume: the monitor's answer, no stat

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self._enabled and self._dropped_folders(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        folders = self._dropped_folders(event.mimeData())
        if folders and self._enabled:
            event.acceptProposedAction()
            self.folders_dropped.emit(folders)
        else:
            event.ignore()
