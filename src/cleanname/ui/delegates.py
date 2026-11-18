"""Item delegates: the Content type column is painted and edited as a combo box."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QModelIndex, QPersistentModelIndex, QRect, Qt, QTimer, Signal
from PySide6.QtCore import QRectF, QSize
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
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
from cleanname.ui.table_model import CONTENT_CHOICES, ContentKeyRole, EditableTypeRole


class _PopupCombo(QComboBox):
    """Combo box that reports when its popup closes (so the editor can be dismissed)."""

    popup_closed = Signal()

    def hidePopup(self) -> None:  # noqa: N802
        super().hidePopup()
        self.popup_closed.emit()


class RowDelegate(QStyledItemDelegate):
    """Text cells over the rounded row background painted by the view (white text when selected)."""

    def initStyleOption(self, option: QStyleOptionViewItem, index) -> None:  # noqa: N802
        super().initStyleOption(option, index)
        if option.state & QStyle.StateFlag.State_Selected:
            option.palette.setColor(QPalette.ColorRole.Text, QColor("#ffffff"))
            option.palette.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802
        size = super().sizeHint(option, index)
        return QSize(size.width(), style.ROW_HEIGHT)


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
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        theme = style.current_theme()
        rect = QRectF(option.rect).adjusted(2, 4, -2, -4)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 55) if selected else theme.control)
        painter.drawRoundedRect(rect, 8, 8)
        fg = QColor("#ffffff") if selected else theme.text
        painter.setPen(fg)
        text_rect = rect.adjusted(10, 0, -24, 0)
        text = option.fontMetrics.elidedText(str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
                                             Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), text)
        pen = QPen(fg if selected else theme.dim, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        cx, cy = rect.right() - 12, rect.center().y()
        painter.drawLine(int(cx - 3), int(cy - 1), int(cx), int(cy + 2))
        painter.drawLine(int(cx), int(cy + 2), int(cx + 3), int(cy - 1))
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
        combo = _PopupCombo(parent)
        theme = style.current_theme()
        combo.setStyleSheet(
            f"QComboBox {{ background: {theme.control_hover.name()}; border: none;"
            f" border-radius: 8px; padding: 2px 10px; }}"
            "QComboBox::drop-down { border: none; width: 18px; }")
        for key, label in CONTENT_CHOICES:
            combo.addItem(label, key)
        combo.setCurrentIndex(combo.findData(index.data(ContentKeyRole)))
        combo.activated.connect(lambda _i, c=combo: self._finish(c, commit=True))
        combo.popup_closed.connect(lambda c=combo: QTimer.singleShot(0, lambda: self._finish(c, commit=False)))
        QTimer.singleShot(0, combo.showPopup)
        return combo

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
        editor.setGeometry(option.rect.adjusted(2, 3, -2, -3))
