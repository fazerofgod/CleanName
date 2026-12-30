"""Reusable widgets painted by the design: buttons, dropdown, search, segmented control, drop zone."""

from __future__ import annotations

import html

from PySide6.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QKeyEvent, QKeySequence, QMouseEvent, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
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


class _NamedButton(QPushButton):
    """Painted button: the accessible name follows the text (or the tooltip for glyph-only buttons)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        # else macOS keeps room for a native frame we do not paint, and the button sits off its row
        self.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self.setAccessibleName(text)

    def setToolTip(self, tip: str) -> None:  # noqa: N802
        super().setToolTip(tip)
        if not self.text():
            self.setAccessibleName(tip)


class ControlButton(_NamedButton):
    """Gradient button painted by the design (text or a vector glyph: gear, plus, minus)."""

    def __init__(self, text: str = "", *, glyph: str | None = None, size: int | None = None,
                 radius: float = style.CONTROL_RADIUS, chevron: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAccessibleName(text)
        self._glyph = glyph
        self._chevron = chevron  # split look: glyph | chevron
        self._radius = radius
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedHeight(size or style.CONTROL_HEIGHT)
        if size is not None:
            self.setFixedWidth(size + (18 if chevron else 0))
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
            center = body.center()
            if self._chevron:
                split = body.right() - 18
                p.setPen(QPen(t.separator, 1))
                p.drawLine(QPointF(split, body.top() + 5), QPointF(split, body.bottom() - 5))
                style.paint_chevron(p, QPointF(split + 9, center.y()), color, 3)
                center.setX((body.left() + split) / 2)
            style.paint_glyph(p, self._glyph, center, color, box=round(body.height() * 0.55))
        else:
            p.setPen(color)
            text = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight,
                                              int(body.width()) - 12)
            p.drawText(body, int(Qt.AlignmentFlag.AlignCenter), text)
        p.end()


class ApplyButton(_NamedButton):
    """Blue pill with a gradient and a bluish shadow; semi-bold white text."""

    def __init__(self, text: str = "Apply", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAccessibleName(text)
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
        self.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)  # painted by us: see _NamedButton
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


class _SegmentButton(_NamedButton):
    """Checkable label of the segmented control (the control paints the background)."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAccessibleName(text)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 22, 27)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(24, 27)  # the sidebar is narrow: segments shrink instead of widening it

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
        self.setAccessibleName("View")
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
        self.setFixedSize(64, 56)
        self.active = False

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        p = QPainter(self)
        style.paint_drop_icon(p, QRectF(self.rect()).adjusted(4, 4, -4, -4), t.accent if self.active else t.dim)
        p.end()


class DropZone(QWidget):
    """Empty-list state: a big dashed rounded frame inviting to drop files or folders."""

    select_requested = Signal()  # the link of the subtitle was clicked

    def __init__(self, title: str, subtitle: str, parent: QWidget | None = None, *,
                 link: str | None = None) -> None:
        """``link``: the part of ``subtitle`` that is a clickable link (``select_requested``)."""
        super().__init__(parent)
        self._active = False
        self._subtitle = subtitle
        self._link = link if link and link in subtitle else None
        self._pending: str | None = None
        box = QVBoxLayout(self)
        box.setSpacing(8)
        box.addStretch(1)
        self.icon = _DropIcon()
        self.title_label = QLabel(title)
        font = self.title_label.font()
        font.setPointSize(font.pointSize() + 7)
        font.setWeight(QFont.Weight.DemiBold)
        self.title_label.setFont(font)
        self.subtitle_label = QLabel()
        self.subtitle_label.setTextFormat(Qt.TextFormat.RichText)
        self.subtitle_label.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.subtitle_label.setOpenExternalLinks(False)
        self.subtitle_label.linkActivated.connect(lambda _href: self.select_requested.emit())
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
        self._refresh_subtitle()
        style.ThemeHook(self, lambda _t: self._recolor())

    def _refresh_subtitle(self) -> None:
        """Subtitle text: the waiting-drop message, or the default one with its link in the accent colour."""
        if self._pending is not None:
            self.subtitle_label.setText(html.escape(self._pending))
            return
        accent = style.current_theme().accent
        palette = self.subtitle_label.palette()
        palette.setColor(QPalette.ColorRole.Link, accent)
        self.subtitle_label.setPalette(palette)
        text = html.escape(self._subtitle)
        if self._link is not None:
            anchor = (f'<a href="select" style="color: {accent.name()}; text-decoration: none;">'
                      f"{html.escape(self._link)}</a>")
            text = text.replace(html.escape(self._link), anchor, 1)
        self.subtitle_label.setText(text)

    def _recolor(self) -> None:
        t = style.current_theme()
        accent = self._active
        self.icon.active = accent
        self.icon.update()
        self.title_label.setStyleSheet(f"color: {style.css(t.accent if accent else t.text)};")
        shown = accent or self._pending is not None
        self.subtitle_label.setStyleSheet(f"color: {style.css(t.accent if shown else t.dim)};")
        self._refresh_subtitle()

    def set_pending(self, text: str | None) -> None:
        """Show ``text`` (a drop waiting for the running task) in the subtitle; None restores it."""
        if text == self._pending:
            return
        self._pending = text
        self._recolor()

    def pending_text(self) -> str | None:
        return self._pending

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
        self.button = ControlButton("")
        self.button.hide()
        box.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addStretch(2)
        style.ThemeHook(self, lambda t: self.subtitle_label.setStyleSheet(f"color: {style.css(t.dim)};"))

    def set_text(self, title: str, subtitle: str = "", button: str = "") -> None:
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)
        self.button.setText(button)
        self.button.setVisible(bool(button))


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


class _BandOverlay(QWidget):
    """Translucent accent rectangle drawn over the viewport while a selection band is dragged."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def paintEvent(self, _event) -> None:  # noqa: N802
        t = style.current_theme()
        fill, edge = QColor(t.accent), QColor(t.accent)
        fill.setAlpha(46 if t.dark else 36)
        edge.setAlpha(190)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(edge, 1))
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        p.end()


FolderRowRole = Qt.ItemDataRole.UserRole + 21  # True on a folder row of the Files list

_BAND_MODIFIERS = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier  # Ctrl = Cmd on macOS
_AUTOSCROLL_EDGE = 24  # px from the top / bottom edge where the band scrolls the list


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
        # selection band (rubber band) dragged with the left button
        self._band_press: QPoint | None = None  # press position, in content coordinates
        self._band_active = False
        self._band_base: set[QModelIndex] | None = None  # rows kept when Cmd / Shift was held
        self._band_rows: list[QModelIndex] = []
        self._band_span: tuple[int, int] | None = None  # first / last band row of the last update
        self._band_last = QPoint()  # last mouse position, viewport coordinates
        self._band_overlay = _BandOverlay(self.viewport())
        self._band_timer = QTimer(self)
        self._band_timer.setInterval(40)
        self._band_timer.timeout.connect(self._band_autoscroll)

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
        """Rounded alternating background and accent-gradient selection (inset by 2 px); a thin line, indented
        like the row, between a folder and its neighbours of the same level."""
        t = style.current_theme()
        selected = self.selectionModel() is not None and self.selectionModel().isSelected(index)
        width = max(self.viewport().width(), self.header().length() - self.horizontalOffset())
        first = index.siblingAtColumn(0)
        if index.row() > 0 and (first.data(FolderRowRole) or first.siblingAtRow(index.row() - 1).data(FolderRowRole)):
            left = self.visualRect(first).left() - self.indentation()
            painter.fillRect(QRectF(left, option.rect.top(), width - left, 1), t.separator)
        if selected or index.row() % 2 == 1:
            rect = QRectF(0, option.rect.top(), width, option.rect.height()).adjusted(2, 2, -2, -2)
            if selected:
                style.paint_selection(painter, rect, t, 7)
            else:
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(t.row_alt)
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

    # -- selection band ----------------------------------------------------------------------
    def _content_pos(self, pos: QPoint) -> QPoint:
        return QPoint(pos.x() + self.horizontalOffset(), pos.y() + self.verticalOffset())

    def _band_may_start(self, pos: QPoint) -> bool:
        """Not from a check box or a branch arrow: those keep their own click."""
        index = self.indexAt(pos)
        if not index.isValid():
            return True
        if index.column() != 0:
            return True
        left = self.visualRect(index).left()
        if pos.x() < left:  # branch area
            return not self.model().hasChildren(index)
        has_check = index.data(Qt.ItemDataRole.CheckStateRole) is not None
        return not (has_check and pos.x() < left + 28)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._band_stop()
        left = event.button() == Qt.MouseButton.LeftButton
        pos = event.position().toPoint()
        arm = left and self._band_may_start(pos)
        super().mousePressEvent(event)
        if arm:
            self._band_press = self._content_pos(pos)
            self._band_last = pos
            if event.modifiers() & _BAND_MODIFIERS and self.selectionModel() is not None:
                self._band_base = {i.siblingAtColumn(0) for i in self.selectionModel().selectedRows(0)}
            else:
                self._band_base = None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._band_press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            super().mouseMoveEvent(event)
            return
        self._band_last = event.position().toPoint()
        if not self._band_active:
            moved = (self._content_pos(self._band_last) - self._band_press).manhattanLength()
            if moved < QApplication.startDragDistance():
                return
            self._band_start()
        self._band_update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._band_active:
            self._band_stop()
            self.setState(QAbstractItemView.State.NoState)
            event.accept()
            return
        self._band_stop()
        super().mouseReleaseEvent(event)

    def _band_start(self) -> None:
        model = self.model()
        rows: list[QModelIndex] = []
        index = model.index(0, 0) if model is not None and model.rowCount() else QModelIndex()
        while index.isValid():
            rows.append(index)
            index = self.indexBelow(index)
        self._band_rows = rows
        self._band_span = None
        self._band_active = bool(rows)
        if self._band_active:
            self._band_timer.start()

    def _band_stop(self) -> None:
        self._band_press = None
        self._band_active = False
        self._band_base = None
        self._band_rows = []
        self._band_span = None
        self._band_timer.stop()
        self._band_overlay.hide()

    def _band_rect(self) -> QRect:
        """The band in content coordinates (press → current position)."""
        return QRect(self._band_press, self._content_pos(self._band_last)).normalized()

    def _band_update(self) -> None:
        rect = self._band_rect()
        shown = rect.translated(-self.horizontalOffset(), -self.verticalOffset()) \
            .intersected(self.viewport().rect())
        self._band_overlay.setGeometry(shown)
        self._band_overlay.setVisible(shown.width() > 0 and shown.height() > 0)
        self._band_overlay.raise_()
        height = self.visualRect(self._band_rows[0]).height() if self._band_rows else 0
        height = height or style.ROW_HEIGHT
        span = None
        if rect.right() >= 0 and rect.left() <= self.header().length():
            first = max(0, rect.top() // height)
            last = min(len(self._band_rows) - 1, rect.bottom() // height)
            if first <= last:
                span = (first, last)
        if span == self._band_span:
            return
        self._band_span = span
        chosen = set(self._band_rows[span[0]:span[1] + 1]) if span else set()
        if self._band_base:
            chosen |= self._band_base
        self._select_rows(chosen)

    def _select_rows(self, rows: set[QModelIndex]) -> None:
        model = self.selectionModel()
        if model is None:
            return
        last = self.model().columnCount() - 1
        selection = QItemSelection()
        for index in rows:
            selection.select(index, index.siblingAtColumn(last))
        model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect
                     | QItemSelectionModel.SelectionFlag.Rows)

    def _band_autoscroll(self) -> None:
        if not self._band_active:
            return
        y, bar = self._band_last.y(), self.verticalScrollBar()
        height = self.viewport().height()
        if y < _AUTOSCROLL_EDGE:
            bar.setValue(bar.value() - (1 if y >= 0 else 2))
        elif y > height - _AUTOSCROLL_EDGE:
            bar.setValue(bar.value() + (1 if y <= height else 2))
        else:
            return
        self._band_update()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self.is_editing():
            if event.matches(QKeySequence.StandardKey.SelectAll):
                self.selectAll()
                return
            if event.key() == Qt.Key.Key_Escape and not event.modifiers():
                self.clearSelection()
                return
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
