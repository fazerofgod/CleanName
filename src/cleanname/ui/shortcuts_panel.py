"""Side panel listing the saved folders ("Shortcuts"); presentation only."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from cleanname.core.models import ItemStatus
from cleanname.ui import style

PathRole = Qt.ItemDataRole.UserRole + 1
BadgeRole = Qt.ItemDataRole.UserRole + 2


def badge_text(count: int) -> str:
    return f"{count} to rename"


class _ShortcutDelegate(QStyledItemDelegate):
    """Folder name on the left, a rounded "N to rename" badge on the right."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        count = index.data(BadgeRole)
        plain = QStyleOptionViewItem(option)
        if not count:
            super().paint(painter, plain, index)
            return
        font_metrics = option.fontMetrics
        text = badge_text(int(count))
        width = font_metrics.horizontalAdvance(text) + 12
        height = font_metrics.height() + 2
        badge = QRect(option.rect.right() - width - 4, option.rect.center().y() - height // 2,
                      width, height)
        plain.rect = QRect(option.rect.left(), option.rect.top(),
                           option.rect.width() - width - 8, option.rect.height())
        super().paint(painter, plain, index)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        palette = option.palette
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(style.status_color(ItemStatus.REVIEW, palette))
        painter.drawRoundedRect(badge, height / 2, height / 2)
        painter.setPen(palette.color(QPalette.ColorRole.HighlightedText)
                       if option.state & QStyle.StateFlag.State_Selected else palette.color(
                           QPalette.ColorRole.Base))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        size = super().sizeHint(option, index)
        return QSize(size.width(), max(size.height(), style.ROW_HEIGHT + 4))



class ShortcutsPanel(QWidget):
    """Bookmarked folders with add/remove/verify buttons; accepts dropped folders."""

    add_requested = Signal()
    remove_requested = Signal(list)  # paths of the selected shortcuts
    verify_requested = Signal(list)  # paths of the selected shortcuts (empty: all)
    folders_dropped = Signal(list)  # list[Path]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._enabled = True
        self.setAcceptDrops(True)
        self.setMinimumWidth(150)
        layout = QVBoxLayout(self)
        style.compact(layout)
        header = QHBoxLayout()
        title = QLabel("Shortcuts")
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        header.addWidget(title)
        header.addStretch(1)
        self.add_button = QPushButton("+")
        self.add_button.setToolTip("Add a folder")
        self.remove_button = QPushButton("−")
        self.remove_button.setToolTip("Remove the selected shortcuts")
        for button in (self.add_button, self.remove_button):
            button.setFixedWidth(28)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            header.addWidget(button)
        layout.addLayout(header)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setItemDelegate(_ShortcutDelegate(self.list))
        self.list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.list.setAlternatingRowColors(True)
        layout.addWidget(self.list, 1)
        self.verify_button = QPushButton("Verify")
        self.verify_button.setToolTip("Scan the selected shortcuts (all when none is selected)")
        layout.addWidget(self.verify_button)

        self.add_button.clicked.connect(self.add_requested)
        self.remove_button.clicked.connect(lambda: self.remove_requested.emit(self.selected_paths()))
        self.verify_button.clicked.connect(lambda: self.verify_requested.emit(self.selected_paths()))
        self.list.itemDoubleClicked.connect(
            lambda item: self.verify_requested.emit([item.data(PathRole)]))
        self.list.itemSelectionChanged.connect(self._update_buttons)
        self._update_buttons()

    # -- content -----------------------------------------------------------------------------
    def set_bookmarks(self, paths: list[str], badges: dict[str, int] | None = None) -> None:
        badges = badges or {}
        selected = set(self.selected_paths())
        self.list.clear()
        for path in paths:
            item = QListWidgetItem(Path(path).name or path)
            item.setData(PathRole, path)
            item.setData(BadgeRole, badges.get(path))
            item.setToolTip(path)
            self.list.addItem(item)
            item.setSelected(path in selected)
        self._update_buttons()

    def paths(self) -> list[str]:
        return [self.list.item(r).data(PathRole) for r in range(self.list.count())]

    def selected_paths(self) -> list[str]:
        return [i.data(PathRole) for i in self.list.selectedItems()]

    def badge_of(self, path: str) -> int | None:
        for row in range(self.list.count()):
            if self.list.item(row).data(PathRole) == path:
                return self.list.item(row).data(BadgeRole)
        return None

    def set_enabled_actions(self, enabled: bool) -> None:
        """Buttons follow the busy state of the window (Verify needs at least one shortcut)."""
        self._enabled = enabled
        self._update_buttons()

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
