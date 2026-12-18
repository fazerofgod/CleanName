"""Sunburst chart of the « Sizes » view: concentric rings, breadcrumb and the list of biggest items.

The geometry (angles) comes from :mod:`cleanname.core.sunburst_layout`; here are the painting
(cached in a pixmap, so hovering only repaints the highlighted arc), the colours and the mouse.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve, QPoint, QPointF, QRect, QRectF, QSize, Qt, QVariantAnimation, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QStyledItemDelegate, QToolTip, QWidget,
)

from cleanname.core.cleanup_view import human_size
from cleanname.core.library_index import SizeNode
from cleanname.core.sunburst_layout import Arc, hit_test, layout, resolve
from cleanname.ui import style
from cleanname.ui.table_model import file_icon

RINGS = 4
MIN_ANGLE_DEG = 1.5
MARGIN = 10
CENTER_RATIO = 0.27  # radius of the central disc, relative to the outer radius
LIST_WIDTH = 280
_HUE_OFFSET = 205
_GOLDEN_ANGLE = 137.508


def percent_text(part: int, whole: int) -> str:
    if whole <= 0:
        return "0%"
    pct = 100.0 * part / whole
    return "<1%" if 0 < pct < 1 else f"{pct:.0f}%"


def hue_for(index: int, count: int) -> float:
    """Hue (0-359) of the ``index``-th first-ring element: evenly spread, golden angle when many."""
    if count <= 18:
        return (_HUE_OFFSET + index * 360.0 / max(count, 1)) % 360
    return (_HUE_OFFSET + index * _GOLDEN_ANGLE) % 360


def arc_color(t: style.Theme, depth: int, *, hue: float | None, is_dir: bool, is_other: bool) -> QColor:
    """Categorical colour: lighter and less saturated with the depth; neutral for files, grey for « Smaller items »."""
    level = max(depth - 1, 0)
    if is_other:
        return QColor.fromHslF(0.0, 0.0, (0.40 if t.dark else 0.74) + 0.03 * level)
    sat = (0.56 if t.dark else 0.62) - 0.05 * level
    light = (0.44 if t.dark else 0.50) + 0.06 * level
    if not is_dir:
        sat *= 0.30
        light += 0.02
    return QColor.fromHslF((hue or 0.0) / 360.0, max(sat, 0.0), min(light, 0.9))


def _sector(cx: float, cy: float, r_in: float, r_out: float, start: float, span: float) -> QPainterPath:
    path = QPainterPath()
    outer = QRectF(cx - r_out, cy - r_out, 2 * r_out, 2 * r_out)
    inner = QRectF(cx - r_in, cy - r_in, 2 * r_in, 2 * r_in)
    if span >= 359.9:
        path.setFillRule(Qt.FillRule.OddEvenFill)
        path.addEllipse(outer)
        path.addEllipse(inner)
        return path
    qt_start = 90.0 - start  # Qt: counter-clockwise from 3 o'clock; ours: clockwise from 12
    path.arcMoveTo(outer, qt_start)
    path.arcTo(outer, qt_start, -span)
    path.arcTo(inner, qt_start - span, span)
    path.closeSubpath()
    return path


def ring_text_width(arc_len: float, thickness: float, mid_deg: float) -> float:
    """Room for horizontal text in a ring cell seen at ``mid_deg``: radial at the sides, tangential on top."""
    theta = math.radians(mid_deg)
    radial, tangent = abs(math.sin(theta)), abs(math.cos(theta))
    denom = radial / max(thickness, 1.0) + tangent / max(arc_len, 1.0)
    return 0.88 / denom if denom > 0 else thickness


class SunburstChart(QWidget):
    """Concentric rings of the sizes under the current root; click a folder to zoom, the centre to go back."""

    zoom_changed = Signal()
    hovered_row = Signal(int)  # row of the hovered first-ring ancestor in the list, -1 for none
    context_requested = Signal(object, QPoint)  # SizeNode, global position

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(280, 280)
        self.animated = True
        self._scale = 1.0
        self.last_tooltip = ""
        self._stack: list[SizeNode] = []
        self._arcs: list[Arc] = []
        self._index: dict[tuple[int, ...], int] = {}  # node_path -> position in _arcs
        self._rows: dict[tuple[int, ...], int] = {}  # first-ring node_path -> list row
        self._hues: dict[int, int] = {}  # id(first-ring node) -> hue slot
        self._hue_count = 1
        self._paths: list[QPainterPath] = []
        self._paths_size = QSize()
        self._pixmap: QPixmap | None = None
        self._ghost: QPixmap | None = None
        self._fade = 1.0
        self._mouse_hl: int | None = None
        self._row_hl: int | None = None
        self._center_hover = False
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(180)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_fade)
        self._anim.finished.connect(self._end_fade)
        self.setAccessibleName("Folder sizes")
        style.ThemeHook(self, lambda _t: self._invalidate_pixmap())

    # -- data and zoom -----------------------------------------------------------------------
    def set_root(self, root: SizeNode | None, *, keep_zoom: bool = False) -> None:
        """Show ``root``; with ``keep_zoom`` the same folders (by path) stay opened when they still exist."""
        old = [n.relpath for n in self._stack[1:]] if keep_zoom else []
        self._stack = [root] if root is not None else []
        for relpath in old:
            node = next((c for c in self.current.children if c.relpath == relpath), None) if self._stack else None
            if node is None or not node.is_dir:
                break
            self._stack.append(node)
        self._relayout(animate=False)
        self.zoom_changed.emit()

    @property
    def stack(self) -> list[SizeNode]:
        return list(self._stack)

    @property
    def current(self) -> SizeNode | None:
        return self._stack[-1] if self._stack else None

    @property
    def arcs(self) -> list[Arc]:
        return list(self._arcs)

    def can_go_up(self) -> bool:
        return len(self._stack) > 1

    def zoom_into(self, node: SizeNode) -> bool:
        if not self._stack or not node.is_dir or not node.children:
            return False
        self._stack.append(node)
        self._relayout(animate=True)
        self.zoom_changed.emit()
        return True

    def go_up(self) -> bool:
        return self.go_to(len(self._stack) - 2)

    def go_to(self, level: int) -> bool:
        """Back to the stack level ``level`` (0: the root)."""
        if level < 0 or level >= len(self._stack) - 1:
            return False
        del self._stack[level + 1:]
        self._relayout(animate=True)
        self.zoom_changed.emit()
        return True

    def node_of(self, arc: Arc) -> SizeNode | None:
        return resolve(self._stack[-1], arc.node_path) if self._stack else None

    def top_arcs(self) -> list[Arc]:
        """The first ring, in list order."""
        return [a for a in self._arcs if a.depth == 1]

    def _relayout(self, *, animate: bool) -> None:
        if animate and self.animated and self.isVisible() and self._pixmap is not None:
            self._ghost = self._pixmap
        self._arcs = layout(self._stack[-1], rings=RINGS, min_angle_deg=MIN_ANGLE_DEG) if self._stack else []
        self._index = {a.node_path: i for i, a in enumerate(self._arcs)}
        self._rows = {a.node_path: row for row, a in enumerate(self.top_arcs())}
        self._hues = {}
        if self._stack:
            kids = self._stack[0].children
            self._hue_count = max(len(kids), 1)
            self._hues = {id(c): i for i, c in enumerate(kids)}
        node = self.current
        self.setAccessibleDescription(f"{node.name}, {human_size(node.size)}" if node else "No folder")
        self._mouse_hl = self._row_hl = None
        self._paths = []
        self._paths_size = QSize()
        self._pixmap = None
        if self._ghost is not None:
            self._fade = 0.0
            self._anim.stop()
            self._anim.start()
        self.update()

    # -- geometry (paths are rebuilt on resize only) -------------------------------------------
    @property
    def scale(self) -> float:
        return self._scale

    @scale.setter
    def scale(self, value: float) -> None:
        value = min(1.0, max(0.4, float(value)))
        if abs(value - self._scale) < 1e-9:
            return
        self._scale = value
        self._paths = []  # rebuilt with the new radius (hit-testing uses the same geometry)
        self._paths_size = QSize()
        self._invalidate_pixmap()
        self.update()

    def _geometry(self) -> tuple[float, float, float, float, float]:
        """centre x, centre y, centre radius, ring thickness, outer radius."""
        outer = max((min(self.width(), self.height()) / 2 - MARGIN) * self._scale, 20.0)
        center = outer * CENTER_RATIO
        return self.width() / 2, self.height() / 2, center, (outer - center) / RINGS, outer

    def _ensure_paths(self) -> None:
        if self._paths_size == self.size() and len(self._paths) == len(self._arcs):
            return
        cx, cy, c, thick, _outer = self._geometry()
        self._paths = [_sector(cx, cy, c + (a.depth - 1) * thick, c + a.depth * thick,
                               a.start_deg, a.span_deg) for a in self._arcs]
        self._paths_size = self.size()
        self._pixmap = None

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._paths = []
        self._pixmap = None
        self._ghost = None

    def _invalidate_pixmap(self) -> None:
        self._pixmap = None
        self._ghost = None

    # -- colours -----------------------------------------------------------------------------
    def _hue_of(self, arc: Arc) -> float | None:
        if len(self._stack) > 1:
            top = self._stack[1]
        else:
            top = resolve(self._stack[0], arc.node_path[:1]) if self._stack else None
        slot = self._hues.get(id(top)) if top is not None else None
        return None if slot is None else hue_for(slot, self._hue_count)

    def color_of(self, arc: Arc) -> QColor:
        return arc_color(style.current_theme(), arc.depth, hue=self._hue_of(arc),
                         is_dir=arc.is_dir, is_other=arc.is_other)

    # -- painting ----------------------------------------------------------------------------
    def _render_pixmap(self) -> QPixmap:
        t = style.current_theme()
        ratio = self.devicePixelRatioF()
        pix = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        _cx, _cy, c, thick, outer = self._geometry()
        if not self._arcs:  # nothing to show: a faint empty ring
            ring = _sector(self.width() / 2, self.height() / 2, c, c + thick, 0.0, 360.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(style.blend(t.window, t.text, 0.05))
            p.drawPath(ring)
        separator = QPen(t.window, 1.3)
        separator.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        font = QFont(self.font())
        font.setPixelSize(11)
        metrics = QFontMetrics(font)
        for arc, path in zip(self._arcs, self._paths, strict=True):
            color = self.color_of(arc)
            p.setPen(separator)
            p.setBrush(color)
            p.drawPath(path)
        p.setFont(font)
        cx, cy = self.width() / 2, self.height() / 2
        for arc in self._arcs:
            mid_r = c + (arc.depth - 0.5) * thick
            arc_len = math.radians(arc.span_deg) * mid_r
            room = ring_text_width(arc_len, thick, arc.mid_deg)
            if room < 46 or arc_len < 16:
                continue
            color = self.color_of(arc)
            text = metrics.elidedText(arc.name, Qt.TextElideMode.ElideMiddle, int(room))
            theta = math.radians(arc.mid_deg)
            at = QPointF(cx + mid_r * math.sin(theta), cy - mid_r * math.cos(theta))
            box = QRectF(at.x() - room / 2, at.y() - 8, room, 16)
            p.setPen(QColor(20, 20, 24, 225) if color.lightnessF() > 0.62 else QColor(255, 255, 255, 235))
            p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)
        p.end()
        return pix

    def paintEvent(self, event) -> None:  # noqa: N802
        self._ensure_paths()
        if self._pixmap is None:
            self._pixmap = self._render_pixmap()
        t = style.current_theme()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        if self._ghost is not None and self._fade < 1.0:
            p.setOpacity(1.0 - self._fade)
            p.drawPixmap(0, 0, self._ghost)
            p.setOpacity(self._fade)
        p.drawPixmap(0, 0, self._pixmap)
        p.setOpacity(1.0)
        hl = self._highlight()
        if hl is not None and hl < len(self._paths):
            arc, path = self._arcs[hl], self._paths[hl]
            p.setPen(QPen(t.text if t.dark else QColor(255, 255, 255), 1.6))
            p.setBrush(self.color_of(arc).lighter(125))
            p.drawPath(path)
        self._paint_center(p, t)
        p.end()

    def _paint_center(self, p: QPainter, t: style.Theme) -> None:
        cx, cy, c, _thick, _outer = self._geometry()
        disc = QRectF(cx - c + 2, cy - c + 2, 2 * c - 4, 2 * c - 4)
        fill = style.blend(t.window, t.text, 0.10 if self._center_hover and self.can_go_up() else 0.05)
        p.setPen(QPen(t.separator, 1))
        p.setBrush(fill)
        p.drawEllipse(disc)
        node = self.current
        if node is None:
            return
        width = int(disc.width() * 0.78)
        name_font = QFont(self.font())
        name_font.setPixelSize(max(11, int(c * 0.17)))
        name_font.setBold(True)
        size_font = QFont(self.font())
        size_font.setPixelSize(max(11, int(c * 0.2)))
        small_font = QFont(self.font())
        small_font.setPixelSize(max(10, int(c * 0.12)))
        name_h, size_h, small_h = (QFontMetrics(f).height() for f in (name_font, size_font, small_font))
        lines = [(name_font, QFontMetrics(name_font).elidedText(node.name, Qt.TextElideMode.ElideMiddle, width),
                  t.text, name_h),
                 (size_font, human_size(node.size), t.text, size_h)]
        if self.can_go_up():
            lines.append((small_font, "‹ Back", t.dim, small_h))
        top = cy - sum(line[3] for line in lines) / 2
        for font, text, color, height in lines:
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRectF(cx - width / 2, top, width, height), int(Qt.AlignmentFlag.AlignCenter), text)
            top += height

    # -- hover -------------------------------------------------------------------------------
    def _highlight(self) -> int | None:
        return self._mouse_hl if self._mouse_hl is not None else self._row_hl

    def _repaint_arc(self, index: int | None) -> None:
        if index is not None and index < len(self._paths):
            self.update(self._paths[index].boundingRect().toAlignedRect().adjusted(-4, -4, 4, 4))

    def _set_highlights(self, mouse: int | None, row: int | None) -> None:
        before = self._highlight()
        self._mouse_hl, self._row_hl = mouse, row
        after = self._highlight()
        if before != after:
            self._repaint_arc(before)
            self._repaint_arc(after)

    def set_highlight_row(self, row: int) -> None:
        """Highlight the first-ring arc of list row ``row`` (-1: none); does not emit ``hovered_row``."""
        tops = self.top_arcs()
        index = self._index.get(tops[row].node_path) if 0 <= row < len(tops) else None
        self._set_highlights(self._mouse_hl, index)

    def highlighted_arc(self) -> Arc | None:
        hl = self._highlight()
        return self._arcs[hl] if hl is not None else None

    def hit(self, pos: QPointF | QPoint) -> tuple[str | None, Arc | None]:
        """What is under ``pos``: ("center", None), ("arc", arc) or (None, None)."""
        cx, cy, c, thick, _outer = self._geometry()
        dx, dy = pos.x() - cx, pos.y() - cy
        radius = math.hypot(dx, dy)
        if radius < c:
            return "center", None
        ring = int((radius - c) / thick) + 1
        if ring > RINGS:
            return None, None
        angle = math.degrees(math.atan2(dx, -dy)) % 360.0
        arc = hit_test(self._arcs, angle, ring)
        return ("arc", arc) if arc is not None else (None, None)

    def tooltip_for(self, arc: Arc) -> str:
        parent = resolve(self._stack[-1], arc.node_path[:-1]) if self._stack else None
        whole = parent.size if parent is not None else arc.size
        parent_name = parent.name if parent is not None else ""
        return f"{arc.name} — {human_size(arc.size)} — {percent_text(arc.size, whole)} of {parent_name}"

    def top_row_of(self, arc: Arc) -> int:
        return self._rows.get(arc.node_path[:1], -1)

    def _can_open(self, arc: Arc | None) -> bool:
        return arc is not None and arc.is_dir and not arc.is_other

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        kind, arc = self.hit(event.position())
        hover_index = self._index.get(arc.node_path) if arc is not None else None
        center = kind == "center"
        if center != self._center_hover:
            self._center_hover = center
            cx, cy, c, _t, _o = self._geometry()
            self.update(QRect(int(cx - c), int(cy - c), int(2 * c), int(2 * c)))
        self._set_highlights(hover_index, self._row_hl)
        self.setCursor(Qt.CursorShape.PointingHandCursor
                       if (self._can_open(arc) or (center and self.can_go_up()))
                       else Qt.CursorShape.ArrowCursor)
        if arc is not None:
            self.last_tooltip = self.tooltip_for(arc)
            QToolTip.showText(event.globalPosition().toPoint(), self.last_tooltip, self)
            self.hovered_row.emit(self.top_row_of(arc))
        else:
            self.last_tooltip = ""
            QToolTip.hideText()
            self.hovered_row.emit(-1)

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._center_hover = False
        self._set_highlights(None, self._row_hl)
        self.last_tooltip = ""
        QToolTip.hideText()
        self.hovered_row.emit(-1)
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        kind, arc = self.hit(event.position())
        if kind == "center":
            self.go_up()
        elif self._can_open(arc):
            node = self.node_of(arc)
            if node is not None:
                self.zoom_into(node)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        kind, arc = self.hit(event.pos())
        node = self.current if kind == "center" else (self.node_of(arc) if arc is not None else None)
        if node is not None:
            self.context_requested.emit(node, event.globalPos())

    # -- transition --------------------------------------------------------------------------
    def _on_fade(self, value) -> None:
        self._fade = float(value)
        self.update()

    def _end_fade(self) -> None:
        self._fade = 1.0
        self._ghost = None
        self.update()


# -- breadcrumb ----------------------------------------------------------------------------------

class BreadcrumbBar(QWidget):
    """Clickable path of the zoom: ``All › Movies › Dune``; the last element is the current one."""

    clicked = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self._names: list[str] = []
        self.buttons: list[QPushButton] = []
        self._theme: style.Theme | None = None
        self.setFixedHeight(26)
        style.ThemeHook(self, self._recolor)

    def names(self) -> list[str]:
        return list(self._names)

    def _recolor(self, t: style.Theme) -> None:
        self._theme = t
        self.setStyleSheet(
            f"QPushButton {{ border: none; background: transparent; color: {style.css(t.dim)};"
            f" padding: 2px 5px; border-radius: 5px; }}"
            f"QPushButton:hover {{ background: {style.css(style.blend(t.window, t.text, 0.10))};"
            f" color: {style.css(t.text)}; }}"
            f"QPushButton:disabled {{ color: {style.css(t.text)}; font-weight: 600; }}"
            f"QLabel {{ color: {style.css(t.dim)}; }}")

    def set_names(self, names: list[str]) -> None:
        self._names = list(names)
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.buttons = []
        metrics = self.fontMetrics()
        last = len(names) - 1
        hidden = range(1, last - 3) if len(names) > 6 else range(0)
        for level, name in enumerate(names):
            if level in hidden:
                if level == hidden[0]:
                    self._layout.addWidget(QLabel("… ›"))
                continue
            button = QPushButton(metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, 150))
            button.setFlat(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(name)
            if level == last:
                button.setEnabled(False)
            else:
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _c=False, lv=level: self.clicked.emit(lv))
            self._layout.addWidget(button)
            self.buttons.append(button)
            if level != last:
                self._layout.addWidget(QLabel("›"))
        self._layout.addStretch(1)
        if self._theme is not None:
            self._recolor(self._theme)


# -- list of the biggest items ------------------------------------------------------------------

@dataclass(slots=True)
class SizeRow:
    name: str
    size: int
    fraction: float  # of the biggest row
    percent: str
    color: QColor
    path: str  # absolute path ("" for « Smaller items »)
    is_dir: bool
    is_other: bool
    node: SizeNode | None


class _RowDelegate(QStyledItemDelegate):
    HEIGHT = 44

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(option.rect.width(), self.HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        row: SizeRow = index.data(Qt.ItemDataRole.UserRole)
        view: SizeList = self.parent()
        t = style.current_theme()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(4, 1, -4, -1)
        if index.row() == view.highlighted_row:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(style.blend(t.window, t.text, 0.09))
            painter.drawRoundedRect(rect, 7, 7)
        inner = rect.adjusted(8, 5, -8, -5)
        icon_rect = QRect(int(inner.left()), int(inner.top()), 18, 18)
        if row.is_other:
            painter.setPen(t.dim)
            painter.drawText(icon_rect, int(Qt.AlignmentFlag.AlignCenter), "···")
        else:
            file_icon(Path(row.path), row.is_dir).paint(painter, icon_rect)
        size_text = f"{human_size(row.size)} · {row.percent}"
        metrics = painter.fontMetrics()
        size_w = metrics.horizontalAdvance(size_text)
        text_left = icon_rect.right() + 7
        painter.setPen(t.dim)
        painter.drawText(QRectF(inner.right() - size_w, inner.top(), size_w, 18),
                         int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), size_text)
        painter.setPen(t.text)
        name = metrics.elidedText(row.name, Qt.TextElideMode.ElideMiddle,
                                  int(inner.right() - size_w - 8 - text_left))
        painter.drawText(QRectF(text_left, inner.top(), inner.right() - size_w - 8 - text_left, 18),
                         int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), name)
        track = QRectF(inner.left(), inner.bottom() - 5, inner.width(), 5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(style.blend(t.window, t.text, 0.08))
        painter.drawRoundedRect(track, 2.5, 2.5)
        bar = QRectF(track.left(), track.top(), max(track.width() * row.fraction, 3.0), track.height())
        painter.setBrush(row.color)
        painter.drawRoundedRect(bar, 2.5, 2.5)
        painter.restore()


class SizeList(QListWidget):
    """Biggest items of the current level: icon, name, size and a proportional bar."""

    row_hovered = Signal(int)  # -1: none
    row_clicked = Signal(int)
    row_context = Signal(int, QPoint)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.highlighted_row = -1
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setItemDelegate(_RowDelegate(self))
        self.setFixedWidth(LIST_WIDTH)
        self.setStyleSheet("QListWidget { background: transparent; }")
        self.rows: list[SizeRow] = []

    def set_rows(self, rows: list[SizeRow]) -> None:
        self.rows = rows
        self.highlighted_row = -1
        self.clear()
        for row in rows:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, row)
            item.setToolTip(f"{row.name} — {human_size(row.size)}")
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{row.name}, {human_size(row.size)}, {row.percent}")
            self.addItem(item)
        self.scrollToTop()

    def set_highlight(self, row: int, *, scroll: bool = False) -> None:
        """Highlight ``row`` (-1: none) without emitting ``row_hovered``; ``scroll``: bring it into view."""
        if row == self.highlighted_row:
            return
        previous, self.highlighted_row = self.highlighted_row, row
        for r in (previous, row):
            if 0 <= r < self.count():
                self.viewport().update(self.visualItemRect(self.item(r)))
        if scroll and 0 <= row < self.count():
            self.scrollTo(self.indexFromItem(self.item(row)))

    def _row_at(self, pos: QPoint) -> int:
        item = self.itemAt(pos)
        return self.row(item) if item is not None else -1

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        row = self._row_at(event.position().toPoint())
        self.set_highlight(row)
        self.row_hovered.emit(row)

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.set_highlight(-1)
        self.row_hovered.emit(-1)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            row = self._row_at(event.position().toPoint())
            if row >= 0:
                self.row_clicked.emit(row)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        row = self._row_at(event.pos())
        if row >= 0:
            self.row_context.emit(row, event.globalPos())
