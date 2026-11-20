"""Item delegates: the Content type column is painted and edited as a combo box."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QModelIndex, QPersistentModelIndex, QRect, Qt, QTimer, Signal
from PySide6.QtCore import QPointF, QRectF, QSize
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionComboBox,
    QStyleOptionViewItem,
    QWidget,
)

from cleanname.ui import style
from cleanname.ui.widgets import StyledComboBox
from cleanname.ui.table_model import (
    CONTENT_CHOICES,
    SCOPE_CHOICES,
    ContentKeyRole,
    EditableTypeRole,
    ExtraScopeRole,
    LinkedCountRole,
)


class _PopupCombo(StyledComboBox):
    """Combo box that reports when its popup closes (so the editor can be dismissed)."""

    popup_closed = Signal()

    def hidePopup(self) -> None:  # noqa: N802
        super().hidePopup()
        self.popup_closed.emit()


class RowDelegate(QStyledItemDelegate):
    """Text cells over the rounded row background painted by the view (white text when selected)."""

    def initStyleOption(self, option: QStyleOptionViewItem, index) -> None:  # noqa: N802
        super().initStyleOption(option, index)
        option.backgroundBrush = Qt.BrushStyle.NoBrush  # the view paints the (rounded) row tint
        if option.state & QStyle.StateFlag.State_Selected:
            option.palette.setColor(QPalette.ColorRole.Text, QColor("#ffffff"))
            option.palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        size = super().sizeHint(option, index)
        return QSize(size.width(), style.ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        """Cell text, plus a discreet pill with the number of linked files on parent rows."""
        count = index.data(LinkedCountRole)
        if not count:
            super().paint(painter, option, index)
            return
        font = QFont(option.font)
        font.setPointSizeF(max(8.0, font.pointSizeF() - 2))
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        label = str(count)
        pill_w = max(18, metrics.horizontalAdvance(label) + 12)
        pill_h = 16
        shrunk = QStyleOptionViewItem(option)
        shrunk.rect = option.rect.adjusted(0, 0, -(pill_w + 10), 0)
        super().paint(painter, shrunk, index)
        t = style.current_theme()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        pill = QRectF(option.rect.right() - pill_w - 6, option.rect.center().y() - pill_h / 2 + 0.5,
                      pill_w, pill_h)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(255, 255, 255, 60) if selected else QColor(t.accent)
        if not selected:
            fill.setAlphaF(0.22 if t.dark else 0.16)
        painter.setBrush(fill)
        painter.drawRoundedRect(pill, pill_h / 2, pill_h / 2)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff") if selected else t.accent)
        painter.drawText(pill, int(Qt.AlignmentFlag.AlignCenter), label)
        painter.restore()


class ContentTypeDelegate(RowDelegate):
    """Paints editable cells as a combo box and opens the list with a single click."""

    def _editable(self, index: QModelIndex | QPersistentModelIndex) -> bool:
        return bool(index.data(EditableTypeRole))

    def _combo_option(self, option: QStyleOptionViewItem, index) -> QStyleOptionComboBox:
        combo = QStyleOptionComboBox()
        combo.rect = QRect(option.rect).adjusted(2, 1, -2, -1)
        combo.state = option.state | QStyle.StateFlag.State_Enabled
        combo.currentText = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        combo.editable = False
        combo.frame = True
        combo.palette = option.palette
        return combo

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        if not self._editable(index):
            super().paint(painter, option, index)
            return
        theme = style.current_theme()
        rect = QRectF(option.rect).adjusted(2, 2, -2, -1)
        painter.save()
        body = style.paint_control(painter, rect, theme, radius=7)
        painter.setPen(theme.text)
        text_rect = body.adjusted(10, 0, -22, 0)
        text = option.fontMetrics.elidedText(str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
                                             Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        style.paint_chevron(painter, QPointF(body.right() - 12, body.center().y()), theme.dim, 3.2)
        painter.restore()

    def editorEvent(self, event: QEvent, model, option: QStyleOptionViewItem,  # noqa: N802
                    index: QModelIndex | QPersistentModelIndex) -> bool:
        if (event.type() == QEvent.Type.MouseButtonRelease and self._editable(index)
                and event.button() == Qt.MouseButton.LeftButton
                and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                              | Qt.KeyboardModifier.ShiftModifier))):
            view = option.widget
            if view is not None and hasattr(view, "edit"):
                persistent = QPersistentModelIndex(index)
                QTimer.singleShot(0, lambda: view.edit(QModelIndex(persistent))
                                  if persistent.isValid() else None)
                return True
        return super().editorEvent(event, model, option, index)

    def createEditor(self, parent: QWidget, option: QStyleOptionViewItem,  # noqa: N802
                     index: QModelIndex | QPersistentModelIndex) -> QWidget | None:
        if not self._editable(index):
            return None
        combo = _PopupCombo(parent, compact=True)
        for key, label in CONTENT_CHOICES:
            combo.addItem(label, key)
        if index.data(ExtraScopeRole):  # extra of a series: scope of the extra (Show / Season / Episode)
            for key, label in SCOPE_CHOICES:
                combo.addItem(label, key)
        combo.setCurrentIndex(combo.findData(index.data(ContentKeyRole)))
        combo.activated.connect(lambda _i, c=combo: self._picked(c))
        combo.popup_closed.connect(lambda c=combo: QTimer.singleShot(0, lambda: self._dismissed(c)))
        QTimer.singleShot(0, combo.showPopup)
        return combo

    def _picked(self, combo: QComboBox) -> None:
        """A choice was made: remember it at once, commit once the popup has finished closing."""
        try:
            combo.setProperty("picked", True)
        except RuntimeError:  # editor already deleted
            return
        QTimer.singleShot(0, lambda: self._finish(combo, commit=True))

    def _dismissed(self, combo: QComboBox) -> None:
        """The popup closed: close the editor without commit, unless a choice was made."""
        try:
            if combo.property("picked"):
                return  # the pending commit of the choice closes the editor
        except RuntimeError:
            return
        self._finish(combo, commit=False)

    def _finish(self, combo: QComboBox, *, commit: bool) -> None:
        try:
            if combo.property("finished"):
                return
            combo.setProperty("finished", True)
            if commit:
                self.commitData.emit(combo)
            self.closeEditor.emit(combo)
        except RuntimeError:  # editor already deleted
            return

    def setEditorData(self, editor: QWidget, index) -> None:  # noqa: N802
        if isinstance(editor, QComboBox):
            editor.setCurrentIndex(editor.findData(index.data(ContentKeyRole)))
        else:
            super().setEditorData(editor, index)

    def setModelData(self, editor: QWidget, model, index) -> None:  # noqa: N802
        if isinstance(editor, QComboBox):
            model.setData(index, editor.currentData(), Qt.ItemDataRole.EditRole)
        else:
            super().setModelData(editor, model, index)

    def updateEditorGeometry(self, editor: QWidget, option: QStyleOptionViewItem, index) -> None:  # noqa: N802
        editor.setGeometry(option.rect.adjusted(2, 2, -2, -1))
