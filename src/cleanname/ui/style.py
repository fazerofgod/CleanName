"""Design of the UI: light and dark themes, painted surfaces (gradients, shadows) and metrics."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, QSizeF, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QGuiApplication,
    QImage,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QLayout, QWidget

from cleanname.core.models import ItemStatus

MARGIN = 8
SPACING = 6
ROW_HEIGHT = 28
PAGE_MARGIN = 20
PANEL_MARGIN = 16
FONT_POINTS = 13
ACCENT_LIGHT = "#007AFF"
ACCENT_DARK = "#0A84FF"
DOT_SIZE = 10

_HUES = {"green": 135, "orange": 32, "red": 4}
_pixmap_cache: dict[tuple[int, float], QPixmap] = {}


def is_dark(palette: QPalette) -> bool:
    return palette.color(QPalette.ColorRole.Window).lightness() < 128


def blend(a: QColor, b: QColor, ratio: float) -> QColor:
    """Return ``a`` mixed with ``b`` (``ratio`` is the share of ``b``)."""
    return QColor(
        round(a.red() * (1 - ratio) + b.red() * ratio),
        round(a.green() * (1 - ratio) + b.green() * ratio),
        round(a.blue() * (1 - ratio) + b.blue() * ratio),
    )


def dim_color(palette: QPalette) -> QColor:
    """Attenuated text colour (between text and background)."""
    return blend(palette.color(QPalette.ColorRole.Text), palette.color(QPalette.ColorRole.Base), 0.5)


def _hue_color(name: str, palette: QPalette) -> QColor:
    lightness = 165 if is_dark(palette) else 95
    return QColor.fromHsl(_HUES[name], 170, lightness)


def status_color(status: ItemStatus, palette: QPalette) -> QColor:
    if status in (ItemStatus.READY, ItemStatus.DONE):
        return _hue_color("green", palette)
    if status is ItemStatus.REVIEW:
        return _hue_color("orange", palette)
    if status in (ItemStatus.CONFLICT, ItemStatus.ERROR, ItemStatus.FAILED):
        return _hue_color("red", palette)
    return dim_color(palette)


def status_pixmap(color: QColor, device_pixel_ratio: float = 2.0) -> QPixmap:
    """Small coloured dot, cached per colour and pixel ratio."""
    key = (color.rgba(), device_pixel_ratio)
    cached = _pixmap_cache.get(key)
    if cached is not None:
        return cached
    side = round(DOT_SIZE * device_pixel_ratio)
    pixmap = QPixmap(side, side)
    pixmap.setDevicePixelRatio(device_pixel_ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(0, 0, DOT_SIZE - 1, DOT_SIZE - 1)
    painter.end()
    _pixmap_cache[key] = pixmap
    return pixmap


def compact(layout: QLayout, margin: int = MARGIN) -> None:
    """Apply the compact margins/spacing used throughout the UI."""
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(SPACING)


# -- theme ---------------------------------------------------------------------------------------

def _rgba(r: int, g: int, b: int, a: float) -> QColor:
    return QColor(r, g, b, round(a * 255))


@dataclass(frozen=True, slots=True)
class Theme:
    """Every colour of the design, in a light and a dark variant (see :func:`theme_for`)."""

    dark: bool
    accent: QColor
    accent_hover: QColor
    accent_pressed: QColor
    text: QColor
    dim: QColor
    window: QColor
    sidebar: QColor
    base: QColor
    header_top: QColor
    header_bottom: QColor
    separator: QColor
    # controls (buttons, dropdowns, search field, active segment)
    ctrl: tuple[QColor, QColor]
    ctrl_hover: tuple[QColor, QColor]
    ctrl_pressed: tuple[QColor, QColor]
    ctrl_border: QColor
    ctrl_highlight: QColor
    ctrl_shadow: QColor
    # segmented rail (slightly sunken)
    rail: tuple[QColor, QColor]
    rail_border: QColor
    rail_inner_shadow: QColor
    rail_inner_light: QColor
    # Apply button (accent gradient, also used for the selection)
    apply: tuple[QColor, QColor]
    apply_hover: tuple[QColor, QColor]
    apply_pressed: tuple[QColor, QColor]
    apply_disabled: tuple[QColor, QColor]
    apply_shadow: QColor
    row_alt: QColor
    green: QColor
    orange: QColor
    red: QColor

    # kept for the few places that want a single flat colour
    @property
    def control(self) -> QColor:
        return self.ctrl[1]

    @property
    def control_hover(self) -> QColor:
        return self.ctrl_hover[1]

    @property
    def control_pressed(self) -> QColor:
        return self.ctrl_pressed[1]


def _make_theme(dark: bool) -> Theme:
    def pair(top: str, bottom: str) -> tuple[QColor, QColor]:
        return QColor(top), QColor(bottom)

    if dark:
        window, text = QColor("#1E1E20"), QColor("#ECECEE")
        return Theme(
            dark=True, accent=QColor(ACCENT_DARK), accent_hover=QColor("#2392FF"),
            accent_pressed=QColor("#0873E6"), text=text, dim=blend(text, window, 0.42),
            window=window, sidebar=QColor("#232326"), base=QColor("#262629"),
            header_top=QColor("#2A2A2D"), header_bottom=QColor("#242427"),
            separator=_rgba(255, 255, 255, 0.09),
            ctrl=pair("#4A4A4F", "#3A3A3E"), ctrl_hover=pair("#56565B", "#454549"),
            ctrl_pressed=pair("#34343A", "#2D2D31"), ctrl_border=_rgba(255, 255, 255, 0.10),
            ctrl_highlight=_rgba(255, 255, 255, 0.14), ctrl_shadow=_rgba(0, 0, 0, 0.38),
            rail=pair("#29292C", "#323235"), rail_border=_rgba(255, 255, 255, 0.07),
            rail_inner_shadow=_rgba(0, 0, 0, 0.40), rail_inner_light=_rgba(255, 255, 255, 0.05),
            apply=pair("#3B9BFF", "#0A84FF"), apply_hover=pair("#52A8FF", "#2392FF"),
            apply_pressed=pair("#2F8CEB", "#0873E6"), apply_disabled=pair("#4A4C52", "#404247"),
            apply_shadow=_rgba(10, 132, 255, 0.40), row_alt=_rgba(255, 255, 255, 0.04),
            green=QColor("#30D158"), orange=QColor("#FF9F0A"), red=QColor("#FF453A"))
    window, text = QColor("#F5F5F7"), QColor("#1D1D1F")
    return Theme(
        dark=False, accent=QColor(ACCENT_LIGHT), accent_hover=QColor("#0A6CE0"),
        accent_pressed=QColor("#0559C0"), text=text, dim=blend(text, window, 0.35),
        window=window, sidebar=QColor("#EEEEF1"), base=QColor("#FFFFFF"),
        header_top=QColor("#FCFCFD"), header_bottom=QColor("#F1F1F4"),
        separator=_rgba(0, 0, 0, 0.10),
        ctrl=pair("#FFFFFF", "#F2F2F5"), ctrl_hover=pair("#FFFFFF", "#F8F8FA"),
        ctrl_pressed=pair("#E3E3E8", "#EBEBEF"), ctrl_border=_rgba(0, 0, 0, 0.14),
        ctrl_highlight=_rgba(255, 255, 255, 0.95), ctrl_shadow=_rgba(0, 0, 0, 0.10),
        rail=pair("#E2E2E7", "#EAEAEE"), rail_border=_rgba(0, 0, 0, 0.09),
        rail_inner_shadow=_rgba(0, 0, 0, 0.11), rail_inner_light=_rgba(255, 255, 255, 0.70),
        apply=pair("#2E8BFF", "#0A6CFF"), apply_hover=pair("#4799FF", "#1F7BFF"),
        apply_pressed=pair("#1F76EA", "#0559D6"), apply_disabled=pair("#CDD2DA", "#C2C8D0"),
        apply_shadow=_rgba(10, 108, 255, 0.35), row_alt=_rgba(0, 0, 0, 0.035),
        green=QColor("#34C759"), orange=QColor("#FF9500"), red=QColor("#FF3B30"))


_THEMES = {False: _make_theme(False), True: _make_theme(True)}


def current_theme() -> Theme:
    """Theme of the application palette (widget palettes are altered by style sheets)."""
    return theme_for(QGuiApplication.palette())


def theme_for(palette: QPalette) -> Theme:
    return _THEMES[is_dark(palette)]


def css(color: QColor) -> str:
    """CSS notation of a colour, with its alpha."""
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alphaF():.3f})"


def _vgradient(rect: QRectF, colors: tuple[QColor, QColor]) -> QLinearGradient:
    gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    gradient.setColorAt(0, colors[0])
    gradient.setColorAt(1, colors[1])
    return gradient


def vgradient_brush(rect: QRectF | QRect, top: QColor, bottom: QColor) -> QBrush:
    return QBrush(_vgradient(QRectF(rect), (top, bottom)))


def window_gradient(rect: QRectF | QRect, t: Theme) -> QBrush:
    """Light top-to-bottom gradient of the header."""
    return vgradient_brush(rect, t.header_top, t.header_bottom)


# -- painted surfaces ----------------------------------------------------------------------------

CONTROL_HEIGHT = 32  # widget height of every header control (the painted body is ~29 px)
CONTROL_RADIUS = 8


def _body(rect: QRectF, bottom: float = 2.0) -> QRectF:
    """Painted body of a control: 1 px around for the focus ring, ``bottom`` px for the shadow."""
    return rect.adjusted(1, 1, -1, -bottom)


def _shadow(p: QPainter, body: QRectF, radius: float, color: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    for offset, factor in ((1.6, 0.45), (1.0, 1.0)):
        shade = QColor(color)
        shade.setAlpha(round(color.alpha() * factor))
        p.setBrush(shade)
        p.drawRoundedRect(body.translated(0, offset), radius, radius)


def _focus_ring(p: QPainter, body: QRectF, radius: float, t: Theme) -> None:
    ring = QColor(t.accent)
    ring.setAlpha(170)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(ring, 2))
    p.drawRoundedRect(body, radius, radius)


def paint_control(p: QPainter, rect: QRectF | QRect, t: Theme, *, radius: float = CONTROL_RADIUS,
                  hovered: bool = False, pressed: bool = False, enabled: bool = True,
                  focused: bool = False) -> QRectF:
    """Button-like surface: vertical gradient, 1 px border, top highlight, soft drop shadow.

    Returns the painted body (the room around it holds the shadow and the focus ring).
    """
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = _body(QRectF(rect))
    if enabled:
        _shadow(p, body, radius, t.ctrl_shadow)
    colors = t.ctrl_pressed if pressed and enabled else t.ctrl_hover if hovered and enabled else t.ctrl
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_vgradient(body, colors))
    p.drawRoundedRect(body, radius, radius)
    path = QPainterPath()
    path.addRoundedRect(body, radius, radius)
    p.setClipPath(path)
    p.setPen(QPen(t.ctrl_highlight, 1))
    p.drawLine(QPointF(body.left() + radius * 0.6, body.top() + 1.5),
               QPointF(body.right() - radius * 0.6, body.top() + 1.5))
    p.setClipping(False)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(t.ctrl_border, 1))
    edge = body.adjusted(0.5, 0.5, -0.5, -0.5)
    p.drawRoundedRect(edge, radius - 0.5, radius - 0.5)
    if focused and enabled:
        _focus_ring(p, body, radius, t)
    p.restore()
    return body


def paint_rail(p: QPainter, rect: QRectF | QRect, t: Theme) -> QRectF:
    """Slightly sunken capsule holding the segments (inner shadow at the top, light edge below)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = _body(QRectF(rect), 1.0)
    radius = body.height() / 2
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_vgradient(body, t.rail))
    p.drawRoundedRect(body, radius, radius)
    path = QPainterPath()
    path.addRoundedRect(body, radius, radius)
    p.setClipPath(path)
    p.setPen(QPen(t.rail_inner_shadow, 1.6))
    p.drawLine(QPointF(body.left() + radius, body.top() + 0.8),
               QPointF(body.right() - radius, body.top() + 0.8))
    p.setPen(QPen(t.rail_inner_light, 1))
    p.drawLine(QPointF(body.left() + radius, body.bottom() - 0.5),
               QPointF(body.right() - radius, body.bottom() - 0.5))
    p.setClipping(False)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(t.rail_border, 1))
    p.drawRoundedRect(body.adjusted(0.5, 0.5, -0.5, -0.5), radius - 0.5, radius - 0.5)
    p.restore()
    return body


def paint_apply(p: QPainter, rect: QRectF | QRect, t: Theme, *, hovered: bool = False,
                pressed: bool = False, enabled: bool = True) -> QRectF:
    """Blue gradient pill with a soft bluish shadow (grey and flat when disabled)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = _body(QRectF(rect), 3.0)
    radius = body.height() / 2
    if enabled:
        _shadow(p, body.translated(0, 0.6), radius, t.apply_shadow)
    colors = (t.apply_disabled if not enabled else t.apply_pressed if pressed
              else t.apply_hover if hovered else t.apply)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_vgradient(body, colors))
    p.drawRoundedRect(body, radius, radius)
    if enabled:
        path = QPainterPath()
        path.addRoundedRect(body, radius, radius)
        p.setClipPath(path)
        p.setPen(QPen(QColor(255, 255, 255, 60), 1))
        p.drawLine(QPointF(body.left() + radius * 0.7, body.top() + 1.5),
                   QPointF(body.right() - radius * 0.7, body.top() + 1.5))
        p.setClipping(False)
    p.restore()
    return body


def paint_selection(p: QPainter, rect: QRectF, t: Theme, radius: float = 7) -> None:
    """Rounded selection in an accent gradient (list rows, shortcuts)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_vgradient(rect, t.apply))
    p.drawRoundedRect(rect, radius, radius)
    p.restore()


def paint_pill(p: QPainter, rect: QRectF, top: QColor, bottom: QColor) -> None:
    """Pill (capsule) with a light vertical gradient and a hairline border."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    radius = rect.height() / 2
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_vgradient(rect, (top, bottom)))
    p.drawRoundedRect(rect, radius, radius)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(0, 0, 0, 45), 1))
    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius - 0.5, radius - 0.5)
    p.restore()


def _glyph_pen(color: QColor, width: float = 1.7) -> QPen:
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def paint_chevron(p: QPainter, center: QPointF, color: QColor, half_width: float = 3.6) -> None:
    """Sharp vector chevron pointing down (dropdown indicator)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(_glyph_pen(color, 1.6))
    p.drawPolyline([QPointF(center.x() - half_width, center.y() - half_width * 0.45),
                    QPointF(center.x(), center.y() + half_width * 0.55),
                    QPointF(center.x() + half_width, center.y() - half_width * 0.45)])
    p.restore()


def paint_glyph(p: QPainter, kind: str, center: QPointF, color: QColor, box: float = 16) -> None:
    """Small vector glyphs: ``menu`` (three bars), ``plus``, ``minus``, ``search`` (magnifier),
    ``broom`` (clean) and ``refresh`` (two circular arrows, verify)."""
    if kind in GLYPH_SYMBOLS and paint_system_icon(
            p, QRectF(center.x() - box / 2, center.y() - box / 2, box, box), color, GLYPH_SYMBOLS[kind]):
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(_glyph_pen(color))
    cx, cy = center.x(), center.y()
    if kind == "menu":
        for dy in (-4.5, 0, 4.5):
            p.drawLine(QPointF(cx - 6.5, cy + dy), QPointF(cx + 6.5, cy + dy))
    elif kind == "plus":
        p.drawLine(QPointF(cx - 5, cy), QPointF(cx + 5, cy))
        p.drawLine(QPointF(cx, cy - 5), QPointF(cx, cy + 5))
    elif kind == "minus":
        p.drawLine(QPointF(cx - 5, cy), QPointF(cx + 5, cy))
    elif kind == "search":
        p.setPen(_glyph_pen(color, 1.5))
        p.drawEllipse(QPointF(cx - 1.2, cy - 1.2), 4.3, 4.3)
        p.drawLine(QPointF(cx + 1.9, cy + 1.9), QPointF(cx + 5.4, cy + 5.4))
    elif kind == "broom":
        p.setPen(_glyph_pen(color, 1.5))
        p.drawLine(QPointF(cx + 6.5, cy - 6.5), QPointF(cx + 0.8, cy - 0.8))  # handle
        head = QPainterPath()  # bristles: a wedge opening toward the bottom left
        head.moveTo(cx + 0.8, cy - 0.8)
        head.lineTo(cx + 3.6, cy + 2.0)
        head.lineTo(cx - 4.2, cy + 6.4)
        head.lineTo(cx - 6.4, cy + 4.2)
        head.lineTo(cx - 2.0, cy - 3.6)
        head.closeSubpath()
        p.drawPath(head)
        p.drawLine(QPointF(cx - 1.4, cy + 1.2), QPointF(cx - 3.2, cy + 5.4))
    elif kind == "naming":  # text cursor (I-beam) next to a short line of text
        p.setPen(_glyph_pen(color, 1.5))
        p.drawLine(QPointF(cx - 1.5, cy - 5.5), QPointF(cx - 1.5, cy + 5.5))
        for y in (-5.5, 5.5):
            p.drawLine(QPointF(cx - 4.0, cy + y), QPointF(cx + 1.0, cy + y))
        p.drawLine(QPointF(cx + 3.0, cy - 1.0), QPointF(cx + 6.5, cy - 1.0))
        p.drawLine(QPointF(cx + 3.0, cy + 2.5), QPointF(cx + 6.5, cy + 2.5))
    elif kind == "refresh":
        p.setPen(_glyph_pen(color, 1.5))
        box = QRectF(cx - 5.6, cy - 5.6, 11.2, 11.2)
        for start in (30, 210):  # two arcs of 120 degrees, each ending with an arrow head
            p.drawArc(box, start * 16, 120 * 16)
            angle = math.radians(start + 120)
            tip = QPointF(cx + 5.6 * math.cos(angle), cy - 5.6 * math.sin(angle))
            tangent = angle + math.pi / 2  # direction of travel (counter-clockwise)
            for spread in (2.5, -0.7):
                back = tangent + math.pi + spread * 0.5
                p.drawLine(tip, QPointF(tip.x() + 3.2 * math.cos(back), tip.y() - 3.2 * math.sin(back)))
    p.restore()


def paint_drop_icon(p: QPainter, rect: QRectF, color: QColor) -> None:
    """Vector icon of a tray receiving a downward arrow (drop zone)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(_glyph_pen(color, 3.0))
    p.setBrush(Qt.BrushStyle.NoBrush)
    cx = rect.center().x()
    w, h = rect.width(), rect.height()
    tray = QPainterPath()
    left, right = rect.left() + w * 0.08, rect.right() - w * 0.08
    top, bottom, r = rect.top() + h * 0.56, rect.bottom() - h * 0.04, 9.0
    tray.moveTo(left, top)
    tray.lineTo(left, bottom - r)
    tray.quadTo(left, bottom, left + r, bottom)
    tray.lineTo(right - r, bottom)
    tray.quadTo(right, bottom, right, bottom - r)
    tray.lineTo(right, top)
    p.drawPath(tray)
    p.drawLine(QPointF(cx, rect.top() + h * 0.04), QPointF(cx, rect.top() + h * 0.64))
    p.drawPolyline([QPointF(cx - w * 0.17, rect.top() + h * 0.47),
                    QPointF(cx, rect.top() + h * 0.66),
                    QPointF(cx + w * 0.17, rect.top() + h * 0.47)])
    p.restore()


_SYSTEM_ICONS: dict[str, QIcon | None] = {}  # SF Symbol name -> icon (None: unavailable)

#: glyph kind -> SF Symbol names tried in order (vector drawing when none loads)
GLYPH_SYMBOLS = {"refresh": ("arrow.clockwise",), "broom": ("sparkles", "wand.and.stars", "trash"),
                 "menu": ("line.3.horizontal", "ellipsis.circle"),
                 "naming": ("textformat", "character.cursor.ibeam")}


def system_icon(*names: str) -> QIcon | None:
    """The first macOS SF Symbol of ``names`` that the platform provides, else None."""
    for name in names:
        if name not in _SYSTEM_ICONS:
            icon = QIcon.fromTheme(name)
            _SYSTEM_ICONS[name] = None if icon.isNull() else icon
        if _SYSTEM_ICONS[name] is not None:
            return _SYSTEM_ICONS[name]
    return None


def fit_icon_rect(rect: QRectF, size: QSizeF | QSize) -> QRect:
    """Logical rect of an icon of ``size`` scaled to fit ``rect`` (aspect kept) and centred in it."""
    w, h = float(size.width()), float(size.height())
    if w <= 0 or h <= 0:
        return QRect()
    scale = min(rect.width() / w, rect.height() / h)
    fw, fh = round(w * scale), round(h * scale)
    return QRect(round(rect.center().x() - fw / 2), round(rect.center().y() - fh / 2), fw, fh)


def paint_system_icon(p: QPainter, rect: QRectF, color: QColor, names: tuple[str, ...]) -> bool:
    """Draw the SF Symbol tinted with ``color``, fitted and centred in ``rect`` (the box the
    icon may fill: callers pass about 55 % of the control height); False when unavailable."""
    icon = system_icon(*names)
    if icon is None:
        return False
    ratio = p.device().devicePixelRatioF() if p.device() is not None else 2.0
    side = max(1, int(round(min(rect.width(), rect.height()))))
    pix = icon.pixmap(QSize(side, side), ratio)  # logical size: Qt applies the ratio itself
    if pix.isNull():
        return False
    tint = QPainter(pix)
    tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    tint.fillRect(pix.rect(), color)
    tint.end()
    target = fit_icon_rect(rect, QSizeF(pix.width() / pix.devicePixelRatio(),
                                        pix.height() / pix.devicePixelRatio()))
    p.drawPixmap(target, pix)
    return True


def parent_tint(t: Theme) -> QColor:
    """Very light accent wash behind rows that have linked files (distinct from the alternate row)."""
    return _rgba(t.accent.red(), t.accent.green(), t.accent.blue(), 0.16 if t.dark else 0.10)


def chevron_color(t: Theme) -> QColor:
    return QColor("#f5f5f7") if t.dark else QColor("#111111")


def paint_disclosure(p: QPainter, cell: QRectF, expanded: bool, color: QColor) -> None:
    """Crisp 2 px disclosure chevron centred in ``cell`` (right when collapsed, down when expanded)."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, 2.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    cx, cy = cell.center().x(), cell.center().y()
    pts = ([QPointF(cx - 3.5, cy - 2.2), QPointF(cx, cy + 2.2), QPointF(cx + 3.5, cy - 2.2)] if expanded
           else [QPointF(cx - 2.2, cy - 3.5), QPointF(cx + 2.2, cy), QPointF(cx - 2.2, cy + 3.5)])
    p.drawPolyline(pts)
    p.restore()


def paint_refresh_icon(p: QPainter, rect: QRectF, color: QColor) -> None:
    """Circular arrow: the system symbol tinted with ``color``, else a vector drawing."""
    if paint_system_icon(p, rect, color, GLYPH_SYMBOLS["refresh"]):
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(_glyph_pen(color, 1.6))
    p.setBrush(Qt.BrushStyle.NoBrush)
    box = rect.adjusted(2, 2, -2, -2)
    p.drawArc(box, 60 * 16, 290 * 16)  # open circle, gap at the top right
    cx, cy, r = box.center().x(), box.center().y(), box.width() / 2
    tip = QPointF(cx + r * 0.5, cy - r * 0.87)  # end of the arc (60 degrees)
    p.drawPolyline([QPointF(tip.x() + 3.2, tip.y() - 0.4), tip, QPointF(tip.x() + 0.6, tip.y() + 3.4)])
    p.restore()


_INDICATOR = 16  # logical size of a check indicator, in px


def _indicator_image(t: Theme, state: str, scale: int) -> QImage:
    """Draw one check indicator: state is unchecked, checked, partial or the *_disabled variants."""
    size = _INDICATOR * scale
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(1)
    img.fill(Qt.GlobalColor.transparent)
    disabled = state.endswith("_disabled")
    kind = state.removesuffix("_disabled")
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if disabled:
        p.setOpacity(0.4)
    box = QRectF(0.5 * scale, 0.5 * scale, size - scale, size - scale)
    radius = 4.0 * scale
    if kind == "unchecked":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(t.dim, 1.2 * scale))
        p.drawRoundedRect(box, radius, radius)
    else:
        p.setBrush(t.accent)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(box, radius, radius)
        pen = QPen(QColor("#ffffff"), 2.0 * scale)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        u = scale
        if kind == "checked":
            p.drawPolyline([QPointF(4.3 * u, 8.4 * u), QPointF(7.0 * u, 11.0 * u), QPointF(11.8 * u, 5.0 * u)])
        else:
            p.drawLine(QPointF(4.6 * u, 8.0 * u), QPointF(11.4 * u, 8.0 * u))
    p.end()
    return img


def indicator_images(t: Theme) -> dict[str, str]:
    """PNG files (1x and @2x) of every indicator state for ``t``; returns state -> 1x path.

    Written once per colour set into the temp directory (PNG needs no Qt image plug-in, unlike SVG).
    """
    import tempfile
    from pathlib import Path

    key = f"{t.accent.rgba():08x}{t.dim.rgba():08x}"
    folder = Path(tempfile.gettempdir()) / f"cleanname-indicators-{key}"
    folder.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    for state in ("unchecked", "checked", "partial",
                  "unchecked_disabled", "checked_disabled", "partial_disabled"):
        path = folder / f"{state}.png"
        if not path.exists() or not path.with_name(f"{state}@2x.png").exists():
            _indicator_image(t, state, 1).save(str(path))
            _indicator_image(t, state, 2).save(str(path.with_name(f"{state}@2x.png")))
        paths[state] = path.as_posix()
    return paths


def paint_check_indicator(p: QPainter, x: float, y: float, state: str, t: Theme | None = None) -> None:
    """Paint one indicator (``unchecked``, ``checked`` or ``partial``) with its top-left at (x, y)."""
    img = _indicator_image(t or current_theme(), state, 2)
    img.setDevicePixelRatio(2)
    p.drawImage(QPointF(x, y), img)


def paint_check_indicator(p: QPainter, x: float, y: float, state: str, t: Theme | None = None) -> None:
    """Paint one indicator (``unchecked``, ``checked`` or ``partial``) with its top-left at (x, y)."""
    img = _indicator_image(t or current_theme(), state, 2)
    img.setDevicePixelRatio(2)
    p.drawImage(QPointF(x, y), img)


def check_indicator_css(t: Theme, views: str = "QTreeView, QTableView") -> str:
    """Check boxes drawn as images (rounded box, white tick / dash on the accent colour)."""
    img = indicator_images(t)
    size = f"width: {_INDICATOR}px; height: {_INDICATOR}px;"
    parts = []
    for sel in views.split(","):
        sel = sel.strip()
        parts.append(
            f"{sel}::indicator {{ {size} image: url({img['unchecked']}); }}"
            f"{sel}::indicator:disabled {{ image: url({img['unchecked_disabled']}); }}"
            f"{sel}::indicator:checked {{ image: url({img['checked']}); }}"
            f"{sel}::indicator:checked:disabled {{ image: url({img['checked_disabled']}); }}"
            f"{sel}::indicator:indeterminate {{ image: url({img['partial']}); }}"
            f"{sel}::indicator:indeterminate:disabled {{ image: url({img['partial_disabled']}); }}")
    return " ".join(parts)


def apply_window_background(widget: QWidget, t: Theme) -> None:
    """Window colour (never pure black); only the Window role is set so the rest follows the system."""
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, t.window)
    widget.setPalette(palette)
    widget.setAutoFillBackground(True)


class ThemeHook(QObject):
    """Calls ``apply(theme)`` now and whenever the light/dark appearance of the application changes.

    Triggers: ``QStyleHints.colorSchemeChanged`` and the palette-change events of ``widget``.
    """

    _EVENTS = (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange,
               QEvent.Type.ThemeChange)

    def __init__(self, widget: QWidget, apply: Callable[[Theme], None]) -> None:
        super().__init__(widget)
        self._widget = widget
        self._apply = apply
        self._dark: bool | None = None
        widget.installEventFilter(self)
        self._hints = QGuiApplication.styleHints()
        self._scheme_slot = lambda _scheme: QTimer.singleShot(0, self.refresh)
        if self._hints is not None:
            self._hints.colorSchemeChanged.connect(self._scheme_slot)
        self.refresh()

    def refresh(self) -> None:
        if not shiboken6.isValid(self._widget):  # the widget is gone: nothing to restyle, stop listening
            if self._hints is not None:
                try:
                    self._hints.colorSchemeChanged.disconnect(self._scheme_slot)
                except (RuntimeError, TypeError):
                    pass
                self._hints = None
            return
        theme = current_theme()
        if theme.dark != self._dark:
            self._dark = theme.dark
            self._apply(theme)
            self._widget.update()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() in self._EVENTS:
            self.refresh()
        return False


class ThemeWatcher(ThemeHook):
    """Re-applies a themed stylesheet when the light/dark appearance of ``widget`` changes."""

    def __init__(self, widget: QWidget, build: Callable[[Theme], str]) -> None:
        super().__init__(widget, lambda theme: widget.setStyleSheet(build(theme)))


def themed_label_color(label: QWidget, pick: Callable[[Theme], QColor], extra: str = "") -> None:
    """Colour ``label`` text with ``pick(theme)``, following light/dark switches."""
    ThemeHook(label, lambda t: label.setStyleSheet(f"color: {css(pick(t))};{extra}"))


# -- vector status icons -------------------------------------------------------------------------

STATE_READY = "ready"
STATE_REVIEW = "review"
STATE_ERROR = "error"
ICON_SIZE = 14
_icon_cache: dict[tuple[str, bool], QIcon] = {}


def state_icon(kind: str, dark: bool) -> QIcon:
    """Check in a green circle / orange triangle / red cross in a circle (painted, cached)."""
    key = (kind, dark)
    cached = _icon_cache.get(key)
    if cached is not None:
        return cached
    ratio = 2
    side = ICON_SIZE * ratio
    pixmap = QPixmap(side, side)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    t = ICON_SIZE
    white = QPen(QColor("#ffffff"), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                 Qt.PenJoinStyle.RoundJoin)
    green, orange, red = (QColor("#30D158" if dark else "#34C759"),
                          QColor("#FF9F0A" if dark else "#FF9500"),
                          QColor("#FF453A" if dark else "#FF3B30"))
    p.setPen(Qt.PenStyle.NoPen)
    if kind == STATE_REVIEW:
        p.setBrush(orange)
        tri = QPainterPath()
        tri.moveTo(t / 2, 0.8)
        tri.lineTo(t - 0.8, t - 1.5)
        tri.lineTo(0.8, t - 1.5)
        tri.closeSubpath()
        p.drawPath(tri)
        p.setPen(white)
        p.drawLine(QPointF(t / 2, 4.6), QPointF(t / 2, 8.4))
        p.drawPoint(QPointF(t / 2, 10.6))
    else:
        p.setBrush(green if kind == STATE_READY else red)
        p.drawEllipse(QRectF(0.5, 0.5, t - 1, t - 1))
        p.setPen(white)
        if kind == STATE_READY:
            p.drawPolyline([QPointF(4, 7.4), QPointF(6.2, 9.6), QPointF(10, 4.8)])
        else:
            p.drawLine(QPointF(4.8, 4.8), QPointF(9.2, 9.2))
            p.drawLine(QPointF(9.2, 4.8), QPointF(4.8, 9.2))
    p.end()
    icon = QIcon(pixmap)
    _icon_cache[key] = icon
    return icon
