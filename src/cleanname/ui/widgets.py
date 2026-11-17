"""Small reusable widgets: segmented control, item table view and drop-aware central area."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QKeyEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QPushButton,
    QStackedWidget,
    QTableView,
    QWidget,
)

from cleanname.ui import style


class SegmentedControl(QWidget):
    """Exclusive row of checkable buttons; emits ``selected(index)`` on user clicks."""

    selected = Signal(int)

    def __init__(self, labels: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: list[QPushButton] = []
        for index, label in enumerate(labels):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._group.addButton(button, index)
            layout.addWidget(button)
            self.buttons.append(button)
        self._group.idClicked.connect(self.selected)

    def set_current(self, index: int) -> None:
        self.buttons[index].setChecked(True)

    def current(self) -> int:
        return self._group.checkedId()


class _DropOverlay(QWidget):
    """Transparent frame drawn over the central area while a drag hovers the window."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self.palette().color(QPalette.ColorRole.Highlight)
        pen = QPen(color, 3)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        fill = color
        fill.setAlpha(28)
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(4, 4, -4, -4), 8, 8)


class CentralArea(QStackedWidget):
    """Stacked empty-state/table area with a drop highlight."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._overlay = _DropOverlay(self)

    def set_drop_active(self, active: bool) -> None:
        self._overlay.setVisible(active)
        if active:
            self._overlay.raise_()

    def drop_active(self) -> bool:
        return self._overlay.isVisibleTo(self)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._overlay.setGeometry(self.rect())


class ItemTableView(QTableView):
    """Compact multi-selection table; forwards Return/Space to the window."""

    edit_requested = Signal()
    toggle_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setAlternatingRowColors(True)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setWordWrap(False)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                             | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        vheader = self.verticalHeader()
        vheader.setVisible(False)
        vheader.setSectionResizeMode(vheader.ResizeMode.Fixed)
        vheader.setDefaultSectionSize(style.ROW_HEIGHT)
        hheader = self.horizontalHeader()
        hheader.setStretchLastSection(False)
        hheader.setSectionsMovable(False)
        hheader.setHighlightSections(False)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self.state() != QAbstractItemView.State.EditingState:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.edit_requested.emit()
                return
            if event.key() == Qt.Key.Key_Space and not event.modifiers():
                self.toggle_requested.emit()
                return
        super().keyPressEvent(event)
