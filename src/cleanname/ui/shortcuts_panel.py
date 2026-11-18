"""Side panel listing the saved folders ("Shortcuts"); presentation only."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.ui import style
from cleanname.ui.table_model import file_icon
from cleanname.ui.widgets import ControlButton

PathRole = Qt.ItemDataRole.UserRole + 1
BadgeRole = Qt.ItemDataRole.UserRole + 2
MissingRole = Qt.ItemDataRole.UserRole + 3
_ROW_HEIGHT = 32


CHECK_TEXT = "✓"


def badge_text(count: int) -> str:
    return str(count)


class _ShortcutDelegate(QStyledItemDelegate):
    """Rounded row (accent gradient when selected), folder icon, name and the verification result.

    Result: a gradient pill with the count to rename, a green check when nothing is to be renamed,
    an orange "missing" pill when the folder is gone; nothing for a shortcut never verified.
    """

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
        if isinstance(icon, QIcon):
            mode = QIcon.Mode.Disabled if missing and not selected else QIcon.Mode.Normal
            icon.paint(painter, QRect(int(left), int(row.center().y()) - 9, 18, 18), mode=mode)
        left += 26
        right = row.right() - 8
        small = QFont(option.font)
        small.setPointSizeF(max(option.font.pointSizeF() - 1.5, 8))
        small.setWeight(QFont.Weight.DemiBold)
        painter.setFont(small)
        metrics = painter.fontMetrics()
        if missing or count is not None:
            if missing:
                text, top, bottom, ink = "missing", theme.orange.lighter(112), theme.orange, QColor("#ffffff")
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


class ShortcutsPanel(QWidget):
    """Bookmarked folders with add/remove buttons and Verify All; accepts dropped folders."""

    add_requested = Signal()
    remove_requested = Signal(list)  # paths of the selected shortcuts
    verify_requested = Signal(list)  # paths to verify (empty: all)
    folders_dropped = Signal(list)  # list[Path]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._enabled = True
        self.setAcceptDrops(True)
        self.setMinimumWidth(170)
        layout = QVBoxLayout(self)
        style.compact(layout, style.PANEL_MARGIN)
        layout.setSpacing(10)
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
        self.remove_button.setToolTip("Remove the selected shortcuts")
        for button in (self.add_button, self.remove_button):
            header.addWidget(button)
        layout.addLayout(header)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setItemDelegate(_ShortcutDelegate(self.list))
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setFrameShape(QListWidget.Shape.NoFrame)
        layout.addWidget(self.list, 1)
        self.verify_button = ControlButton("Verify All")
        self.verify_button.setToolTip("Scan every shortcut (⌘R)")
        layout.addWidget(self.verify_button)

        self.add_button.clicked.connect(self.add_requested)
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self.selected_paths()))
        self.verify_button.clicked.connect(lambda: self.verify_requested.emit([]))
        self.list.itemDoubleClicked.connect(
            lambda item: self.verify_requested.emit([item.data(PathRole)]))
        self.list.itemSelectionChanged.connect(self._update_buttons)
        style.ThemeWatcher(self.list, lambda _t: "QListWidget { background: transparent; border: none; outline: 0; }")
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
        selected = set(self.selected_paths())
        self.list.clear()
        for path in paths:
            item = QListWidgetItem(Path(path).name or path)
            item.setData(PathRole, path)
            item.setData(BadgeRole, badges.get(path))
            item.setData(MissingRole, path in missing)
            item.setIcon(alert if path in missing else folder_icon)
            item.setToolTip(tooltips.get(path) or (f"{path} (missing)" if path in missing else path))
            self.list.addItem(item)
            item.setSelected(path in selected)
        self._update_buttons()

    def paths(self) -> list[str]:
        return [self.list.item(r).data(PathRole) for r in range(self.list.count())]

    def selected_paths(self) -> list[str]:
        return [i.data(PathRole) for i in self.list.selectedItems()]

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
        self.remove_button.setEnabled(enabled and bool(self.list.selectedItems()))
        self.verify_button.setEnabled(enabled and self.list.count() > 0)

    # -- drag and drop -----------------------------------------------------------------------
    @staticmethod
    def _dropped_folders(mime) -> list[Path]:
        if not mime.hasUrls():
            return []
        paths = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
        return [p for p in paths if p.is_dir()]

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
