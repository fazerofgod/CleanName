"""Reusable widgets painted by the design: buttons, dropdown, search, segmented control, drop zone."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStatusBar,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from cleanname.ui import style


class ControlButton(QPushButton):
    """Gradient button painted by the design (text or a vector glyph: menu, plus, minus)."""

    def __init__(self, text: str = "", *, glyph: str | None = None, size: int | None = None,
                 radius: float = style.CONTROL_RADIUS, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._glyph = glyph
        self._radius = radius
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedHeight(size or style.CONTROL_HEIGHT)
        if size is not None:
            self.setFixedWidth(size)
        elif glyph:
            self.setFixedWidth(style.CONTROL_HEIGHT)

    def sizeHint(self) -> QSize:  # noqa: N802
        if self._glyph:
            return QSize(self.width(), self.height())
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 32, self.height())

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        body = style.paint_control(p, self.rect(), t, radius=self._radius, hovered=self.underMouse(),
                                   pressed=self.isDown(), enabled=self.isEnabled(),
                                   focused=self.hasFocus())
        color = t.text if self.isEnabled() else t.dim
        if self._glyph:
            style.paint_glyph(p, self._glyph, body.center(), color, box=round(body.height() * 0.55))
        else:
            p.setPen(color)
            text = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                              int(body.width()) - 12)
            p.drawText(body, int(Qt.AlignmentFlag.AlignCenter), text)
        p.end()


class ApplyButton(QPushButton):
    """Blue pill with a gradient and a bluish shadow; semi-bold white text."""

    def __init__(self, text: str = "Apply", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedHeight(style.CONTROL_HEIGHT)
        self.setMinimumWidth(104)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(max(104, self.fontMetrics().horizontalAdvance(self.text()) + 48), self.height())

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        body = style.paint_apply(p, self.rect(), t, hovered=self.underMouse(), pressed=self.isDown(),
                                 enabled=self.isEnabled())
        p.setPen(QColor("#ffffff") if self.isEnabled() else QColor(255, 255, 255, 190 if not t.dark else 120))
        p.drawText(body, int(Qt.AlignmentFlag.AlignCenter), self.text())
        p.end()


class StyledComboBox(QComboBox):
    """Dropdown drawn by the design (gradient, shadow, sharp chevron); the popup stays native."""

    def __init__(self, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self._compact = compact
        self._open = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if not compact:
            self.setFixedHeight(style.CONTROL_HEIGHT)

    def sizeHint(self) -> QSize:  # noqa: N802
        metrics = self.fontMetrics()
        width = max((metrics.horizontalAdvance(self.itemText(i)) for i in range(self.count())),
                    default=40)
        return QSize(width + (14 if self._compact else 18) + 26,
                     self.height() if not self._compact else 24)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def showPopup(self) -> None:  # noqa: N802
        self._open = True
        self.update()
        super().showPopup()

    def hidePopup(self) -> None:  # noqa: N802
        super().hidePopup()
        self._open = False
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        radius = 7 if self._compact else style.CONTROL_RADIUS
        body = style.paint_control(p, self.rect(), t, radius=radius, hovered=self.underMouse(),
                                   pressed=self._open, enabled=self.isEnabled(),
                                   focused=self.hasFocus())
        color = t.text if self.isEnabled() else t.dim
        left = 10 if self._compact else 12
        text_rect = QRectF(body.left() + left, body.top(), body.width() - left - 24, body.height())
        p.setPen(color)
        text = p.fontMetrics().elidedText(self.currentText(), Qt.TextElideMode.ElideRight,
                                          int(text_rect.width()))
        p.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        style.paint_chevron(p, QPointF(body.right() - 13, body.center().y()), t.dim)
        p.end()


class SearchField(QLineEdit):
    """Search box: same surface as the buttons, magnifier on the left, clear button on the right."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(style.CONTROL_HEIGHT)
        self.setClearButtonEnabled(True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        style.ThemeWatcher(self, lambda t: (
            "QLineEdit { background: transparent; border: none; padding: 0 8px 1px 30px;"
            f" color: {style.css(t.text)}; selection-background-color: {style.css(t.accent)};"
            " selection-color: #ffffff; }"))

    def paintEvent(self, event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        body = style.paint_control(p, self.rect(), t, hovered=self.underMouse(),
                                   enabled=self.isEnabled(), focused=self.hasFocus())
        style.paint_glyph(p, "search", QPointF(body.left() + 15, body.center().y() - 0.5), t.dim)
        p.end()
        super().paintEvent(event)


class _SegmentButton(QPushButton):
    """Checkable label of the segmented control (the control paints the background)."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 34, 27)

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        ink = t.text if (self.isChecked() or self.underMouse()) and self.isEnabled() else t.dim
        if not self.isEnabled():  # greyed out: fainter than the other inactive segments
            ink = QColor(ink)
            ink.setAlpha(110)
        p.setPen(ink)
        p.drawText(self.rect().adjusted(0, 0, 0, -2), int(Qt.AlignmentFlag.AlignCenter), self.text())
        p.end()


class SegmentedControl(QWidget):
    """Exclusive segments in a sunken capsule rail; the active one is raised.

    Same height as the buttons. Emits ``selected(index)`` on user clicks.
    """

    selected = Signal(int)

    def __init__(self, labels: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmented")
        self.setFixedHeight(style.CONTROL_HEIGHT)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 3)
        layout.setSpacing(0)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: list[QPushButton] = []
        for index, label in enumerate(labels):
            button = _SegmentButton(label)
            self._group.addButton(button, index)
            layout.addWidget(button)
            self.buttons.append(button)
        self._group.idClicked.connect(self.selected)
        self._group.idToggled.connect(lambda *_: self.update())

    def set_current(self, index: int) -> None:
        self.buttons[index].setChecked(True)
        self.update()

    def current(self) -> int:
        return self._group.checkedId()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        style.paint_rail(p, self.rect(), t)
        for button in self.buttons:
            if button.isChecked():
                style.paint_control(p, button.geometry(), t, radius=(button.height() - 3) / 2,
                                    hovered=False, pressed=button.isDown())
        p.end()


class FooterBar(QStatusBar):
    """Status bar whose message honours the left margin (summary left, counters right)."""

    def paintEvent(self, event) -> None:  # noqa: N802
        t = style.current_theme()
        painter = QPainter(self)
        painter.fillRect(self.rect(), t.header_bottom)
        painter.setPen(QPen(t.separator, 1))
        painter.drawLine(0, 0, self.width(), 0)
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


class _DropIcon(QWidget):
    """Vector icon (tray and arrow) of the drop zone."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(88, 76)
        self.active = False

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        style.paint_drop_icon(p, QRectF(self.rect()).adjusted(8, 4, -8, -4), t.accent if self.active else t.dim)
        p.end()


class DropZone(QWidget):
    """Empty-list state: a big dashed rounded frame inviting to drop files or folders."""

    def __init__(self, title: str, subtitle: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._active = False
        box = QVBoxLayout(self)
        box.setSpacing(8)
        box.addStretch(1)
        self.icon = _DropIcon()
        self.title_label = QLabel(title)
        font = self.title_label.font()
        font.setPointSize(font.pointSize() + 7)
        font.setWeight(QFont.Weight.DemiBold)
        self.title_label.setFont(font)
        self.subtitle_label = QLabel(subtitle)
        subfont = self.subtitle_label.font()
        subfont.setPointSize(subfont.pointSize() + 1)
        self.subtitle_label.setFont(subfont)
        for widget in (self.title_label, self.subtitle_label):
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addSpacing(6)
        box.addWidget(self.title_label)
        box.addWidget(self.subtitle_label)
        box.addStretch(1)
        style.ThemeHook(self, lambda _t: self._recolor())

    def _recolor(self) -> None:
        t = style.current_theme()
        accent = self._active
        self.icon.active = accent
        self.icon.update()
        self.title_label.setStyleSheet(f"color: {style.css(t.accent if accent else t.text)};")
        self.subtitle_label.setStyleSheet(f"color: {style.css(t.accent if accent else t.dim)};")

    def set_active(self, active: bool) -> None:
        if active != self._active:
            self._active = active
            self._recolor()
            self.update()

    def is_active(self) -> bool:
        return self._active

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QRectF(self.rect()).adjusted(28, 20, -28, -28)
        if self._active:
            border = QColor(t.accent)
            fill = QColor(t.accent)
            fill.setAlpha(34 if t.dark else 24)
        else:
            border = QColor(t.dim)
            border.setAlpha(150)
            fill = QColor(t.text)
            fill.setAlpha(8)
        pen = QPen(border, 2.2)
        pen.setStyle(Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([5, 5])
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(fill)
        p.drawRoundedRect(frame, 22, 22)
        p.end()


class _DropOverlay(QWidget):
    """Transparent frame drawn over the list while a drag hovers the window."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = style.current_theme().accent
        pen = QPen(color, 3)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        fill = QColor(color)
        fill.setAlpha(28)
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(4, 4, -4, -4), 12, 12)


class NoticePane(QWidget):
    """Centred message (title and subtitle) for a source with nothing to list."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setSpacing(6)
        box.addStretch(1)
        self.title_label = QLabel()
        font = self.title_label.font()
        font.setPointSize(font.pointSize() + 4)
        font.setWeight(QFont.Weight.DemiBold)
        self.title_label.setFont(font)
        self.subtitle_label = QLabel()
        for widget in (self.title_label, self.subtitle_label):
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            widget.setWordWrap(True)
            box.addWidget(widget)
        box.addStretch(2)
        style.ThemeHook(self, lambda t: self.subtitle_label.setStyleSheet(f"color: {style.css(t.dim)};"))

    def set_text(self, title: str, subtitle: str = "") -> None:
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)


class LoadBar(QWidget):
    """Slim strip above the list: some shortcuts are not loaded yet, with a button to load them."""

    def __init__(self, text: str = "", button: str = "Load all shortcuts", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setVisible(False)
        row = QHBoxLayout(self)
        row.setContentsMargins(style.PAGE_MARGIN, 10, style.PAGE_MARGIN, 0)
        row.setSpacing(10)
        self.label = QLabel(text)
        self.button = ControlButton(button)
        row.addWidget(self.label, 1)
        row.addWidget(self.button)
        style.ThemeHook(self, lambda t: (style.apply_window_background(self, t),
                                         self.label.setStyleSheet(f"color: {style.css(t.dim)};")))


class CentralArea(QStackedWidget):
    """Stacked drop-zone/list area with a drop highlight (accent colour while a drag hovers)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._overlay = _DropOverlay(self)
        self._drop_active = False
        style.ThemeHook(self, lambda t: style.apply_window_background(self, t))

    def set_drop_active(self, active: bool) -> None:
        self._drop_active = active
        zone = self.currentWidget()
        on_zone = isinstance(zone, DropZone)
        for index in range(self.count()):
            widget = self.widget(index)
            if isinstance(widget, DropZone):
                widget.set_active(active)
        self._overlay.setVisible(active and not on_zone)
        if active:
            self._overlay.raise_()

    def drop_active(self) -> bool:
        return self._drop_active

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._overlay.setGeometry(self.rect())


_CHECK_SIZE = style._INDICATOR  # side of a check indicator, in px
_CHECK_PAD = 4  # space between the indicator and the label / row edge


class CheckHeader(QHeaderView):
    """Horizontal header with a check box at the left of the first section (check all visible rows).

    The box is hidden while its state is None (nothing to check). A click on it emits
    ``toggle_requested`` and never sorts.
    """

    toggle_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, offset: int = 0) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._state: Qt.CheckState | None = None
        self._offset = offset  # indentation of the rows (the branch arrow) before their check boxes
        self._pressed = False

    @property
    def check_state(self) -> Qt.CheckState | None:
        return self._state

    def set_check_state(self, state: Qt.CheckState | None) -> None:
        if state != self._state:
            self._state = state
            self.viewport().update()

    def label_padding(self) -> int:
        """Left padding of the first section label, so it starts after the check box."""
        return self._offset + _CHECK_PAD + _CHECK_SIZE + 6

    def _box(self) -> QRectF:
        x = self.sectionViewportPosition(self.logicalIndex(0)) + self._offset + _CHECK_PAD
        return QRectF(x, (self.height() - _CHECK_SIZE) / 2, _CHECK_SIZE, _CHECK_SIZE)

    def paintSection(self, painter: QPainter, rect, logical_index: int) -> None:  # noqa: N802
        super().paintSection(painter, rect, logical_index)
        if logical_index != 0 or self._state is None:
            return
        name = {Qt.CheckState.Checked: "checked", Qt.CheckState.PartiallyChecked: "partial"}.get(
            self._state, "unchecked")
        box = self._box()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        style.paint_check_indicator(painter, rect.left() + self._offset + _CHECK_PAD, box.top(), name)
        painter.restore()

    def _on_box(self, event: QMouseEvent) -> bool:
        return self._state is not None and self._box().adjusted(-3, -3, 3, 3).contains(event.position())

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._on_box(event):
            self._pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._pressed:
            self._pressed = False
            if self._on_box(event):
                self.toggle_requested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ItemTreeView(QTreeView):
    """Compact multi-selection tree/list; Return starts editing the name, Space toggles the checks."""

    edit_requested = Signal()
    check_toggle_requested = Signal()  # Space: check or uncheck the selected rows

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
        self._check_header = CheckHeader(self, offset=18 if nested else 0)
        self.setHeader(self._check_header)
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

    @property
    def check_header(self) -> CheckHeader:
        return self._check_header

    def _build_qss(self, t: style.Theme) -> str:
        """Selection and alternate colours are painted by drawRow; the style stays out of it."""
        return (f"QTreeView {{ background: {t.window.name()}; alternate-background-color: transparent;"
                " selection-background-color: transparent; selection-color: #ffffff; outline: 0;"
                " show-decoration-selected: 0; }"
                "QTreeView::item { border: none; }"
                f"QHeaderView {{ background: {t.window.name()}; }}"
                f"QHeaderView::section {{ background: {t.window.name()}; color: {t.dim.name()};"
                f" font-weight: 600; border: none; border-bottom: 1px solid {style.css(t.separator)};"
                " padding: 6px 8px; }"
                f"QHeaderView::section:first {{ padding-left: {self._check_header.label_padding()}px; }}"
                + style.check_indicator_css(t, "QTreeView"))

    def drawRow(self, painter, option, index) -> None:  # noqa: N802
        """Rounded alternating background (inset by 2 px) and rounded accent-gradient selection."""
        t = style.current_theme()
        selected = self.selectionModel() is not None and self.selectionModel().isSelected(index)
        tint = index.data(Qt.ItemDataRole.BackgroundRole)
        if selected or tint is not None or index.row() % 2 == 1:
            width = max(self.viewport().width(), self.header().length() - self.horizontalOffset())
            rect = QRectF(0, option.rect.top(), width, option.rect.height()).adjusted(2, 2, -2, -2)
            if selected:
                style.paint_selection(painter, rect, t, 7)
            else:
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(tint if tint is not None else t.row_alt)
                painter.drawRoundedRect(rect, 7, 7)
                painter.restore()
        super().drawRow(painter, option, index)

    def drawBranches(self, painter, rect, index) -> None:  # noqa: N802
        """Bold, high-contrast chevron in the last indentation cell of rows that have children."""
        if not self.rootIsDecorated() or not self.model() or not self.model().hasChildren(index):
            return
        width = self.indentation()
        cell = QRectF(rect.right() - width + 1, rect.top(), width, rect.height())
        selected = self.selectionModel() is not None and self.selectionModel().isSelected(index)
        color = QColor("#ffffff") if selected else style.chevron_color(style.current_theme())
        style.paint_disclosure(painter, cell, self.isExpanded(index), color)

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
        if not self.is_editing() and event.key() == Qt.Key.Key_Space and not event.modifiers() & command:
            self.check_toggle_requested.emit()
            return
        super().keyPressEvent(event)
