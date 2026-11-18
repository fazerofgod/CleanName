"""Small reusable widgets: segmented control, item tree view and drop-aware central area."""

from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QKeyEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import QStatusBar, QStyle, QStyleOption
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTreeView,
    QWidget,
)

from cleanname.ui import style


class SegmentedControl(QWidget):
    """Exclusive row of checkable buttons; emits ``selected(index)`` on user clicks."""

    selected = Signal(int)

    def __init__(self, labels: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmented")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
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
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        style.ThemeWatcher(self, style.segmented_qss)

    def set_current(self, index: int) -> None:
        self.buttons[index].setChecked(True)

    def current(self) -> int:
        return self._group.checkedId()


class FooterBar(QStatusBar):
    """Status bar whose message honours the left margin (summary left, counters right)."""

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        option = QStyleOption()
        option.initFrom(self)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_PanelStatusBar, option, painter, self)
        message = self.currentMessage()
        if message:
            rect = self.contentsRect()
            painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
            text = self.fontMetrics().elidedText(message, Qt.TextElideMode.ElideRight,
                                                 max(rect.width() // 2, 100))
            painter.drawText(rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        painter.end()


class ElidedLabel(QLabel):
    """Single-line label whose text is elided in the middle when too long."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def full_text(self) -> str:
        return self._full

    def set_full_text(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._elide()

    def _elide(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideMiddle,
                                              max(self.width(), 40))
        super().setText(shown)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._elide()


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


class ItemTreeView(QTreeView):
    """Compact multi-selection tree/list; Return starts editing the name."""

    edit_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, nested: bool = True) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setAlternatingRowColors(False)
        self.setFrameShape(QTreeView.Shape.NoFrame)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setWordWrap(False)
        self.setUniformRowHeights(True)
        self.setAllColumnsShowFocus(True)
        self.setRootIsDecorated(nested)
        self.setExpandsOnDoubleClick(False)
        self.setIndentation(18 if nested else 0)
        self.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                             | QAbstractItemView.EditTrigger.EditKeyPressed)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setSortingEnabled(True)
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionsMovable(False)
        header.setHighlightSections(False)
        header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        font = QFont(self.font())
        font.setPointSize(style.FONT_POINTS)
        self.setFont(font)
        self.setIconSize(QSize(16, 16))
        self.setMouseTracking(False)
        style.ThemeWatcher(self, self._build_qss)

    @staticmethod
    def _build_qss(t: style.Theme) -> str:
        """Selection and alternate colours are painted by drawRow; the style stays out of it."""
        return ("QTreeView { background: transparent; alternate-background-color: transparent;"
                " selection-background-color: transparent; selection-color: #ffffff; outline: 0;"
                " show-decoration-selected: 0; }"
                "QTreeView::item { border: none; }"
                f"QHeaderView {{ background: transparent; }}"
                f"QHeaderView::section {{ background: transparent; color: {t.dim.name()};"
                f" font-weight: 600; border: none; border-bottom: 1px solid {t.separator.name()};"
                " padding: 6px 8px; }")

    def drawRow(self, painter, option, index) -> None:  # noqa: N802
        """Rounded alternating background (inset by 2 px) and rounded accent selection."""
        t = style.current_theme()
        selected = self.selectionModel() is not None and self.selectionModel().isSelected(index)
        if selected or index.row() % 2 == 1:
            if selected:
                color = t.accent
            else:
                color = t.row_alt
            width = max(self.viewport().width(), self.header().length() - self.horizontalOffset())
            rect = QRect(0, option.rect.top(), width, option.rect.height()).adjusted(2, 2, -2, -2)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(rect), 7, 7)
            painter.restore()
        super().drawRow(painter, option, index)

    def is_editing(self) -> bool:
        return self.state() == QAbstractItemView.State.EditingState

    def sizeHintForRow(self, row: int) -> int:  # noqa: N802
        return style.ROW_HEIGHT

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        command = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                   | Qt.KeyboardModifier.MetaModifier | Qt.KeyboardModifier.ShiftModifier)
        if not self.is_editing() and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) \
                and not event.modifiers() & command:
            self.edit_requested.emit()
            return
        super().keyPressEvent(event)
