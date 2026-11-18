"""Palette-derived colours and compact metrics shared by the widgets (nothing decorative)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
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

@dataclass(frozen=True, slots=True)
class Theme:
    """Colours derived from a palette (light and dark variants)."""

    dark: bool
    accent: QColor
    accent_hover: QColor
    accent_pressed: QColor
    text: QColor
    dim: QColor
    window: QColor
    base: QColor
    control: QColor
    control_hover: QColor
    control_pressed: QColor
    separator: QColor
    row_alt: QColor
    green: QColor
    orange: QColor
    red: QColor


def current_theme() -> Theme:
    """Theme of the application palette (widget palettes are altered by style sheets)."""
    return theme_for(QGuiApplication.palette())


def theme_for(palette: QPalette) -> Theme:
    dark = is_dark(palette)
    window = palette.color(QPalette.ColorRole.Window)
    base = palette.color(QPalette.ColorRole.Base)
    text = palette.color(QPalette.ColorRole.WindowText)
    accent = QColor(ACCENT_DARK if dark else ACCENT_LIGHT)
    white, black = QColor("#ffffff"), QColor("#000000")
    return Theme(
        dark=dark, accent=accent,
        accent_hover=blend(accent, white, 0.15) if dark else blend(accent, black, 0.10),
        accent_pressed=blend(accent, black, 0.25) if dark else blend(accent, black, 0.22),
        text=text, dim=blend(text, window, 0.45), window=window, base=base,
        control=blend(window, text, 0.08), control_hover=blend(window, text, 0.13),
        control_pressed=blend(window, text, 0.19), separator=blend(window, text, 0.16),
        row_alt=blend(base, text, 0.05 if dark else 0.035),
        green=QColor("#30D158" if dark else "#34C759"),
        orange=QColor("#FF9F0A" if dark else "#FF9500"),
        red=QColor("#FF453A" if dark else "#FF3B30"),
    )


def _c(color: QColor) -> str:
    return color.name()


def pill_qss(t: Theme, selector: str = "QPushButton") -> str:
    """Discrete rounded button."""
    return (f"{selector} {{ background: {_c(t.control)}; color: {_c(t.text)}; border: none;"
            f" border-radius: 13px; padding: 4px 14px; min-height: 18px; }}"
            f"{selector}:hover {{ background: {_c(t.control_hover)}; }}"
            f"{selector}:pressed {{ background: {_c(t.control_pressed)}; }}"
            f"{selector}:disabled {{ color: {_c(t.dim)}; }}")


def apply_button_qss(t: Theme) -> str:
    disabled = blend(t.window, t.text, 0.25)
    return (f"QPushButton#applyButton {{ background: {_c(t.accent)}; color: #ffffff; border: none;"
            f" border-radius: 15px; font-weight: 600; min-height: 32px; max-height: 32px;"
            f" padding: 0 22px; }}"
            f"QPushButton#applyButton:hover {{ background: {_c(t.accent_hover)}; }}"
            f"QPushButton#applyButton:pressed {{ background: {_c(t.accent_pressed)}; }}"
            f"QPushButton#applyButton:disabled {{ background: {_c(disabled)};"
            f" color: rgba(255, 255, 255, 0.75); }}")


def segmented_qss(t: Theme) -> str:
    return (f"QWidget#segmented {{ background: {_c(t.control)}; border-radius: 15px; }}"
            f"QWidget#segmented QPushButton {{ background: transparent; color: {_c(t.text)};"
            f" border: none; border-radius: 13px; padding: 0 16px; min-height: 26px;"
            f" max-height: 26px; }}"
            f"QWidget#segmented QPushButton:checked {{ background: {_c(t.accent)}; color: #ffffff;"
            f" font-weight: 600; }}"
            f"QWidget#segmented QPushButton:hover:!checked {{ background: {_c(t.control_hover)}; }}")


def field_qss(t: Theme) -> str:
    return (f"QLineEdit {{ background: {_c(t.control)}; color: {_c(t.text)}; border: none;"
            f" border-radius: 14px; padding: 4px 12px; min-height: 20px; }}"
            f"QComboBox {{ background: {_c(t.control)}; color: {_c(t.text)}; border: none;"
            f" border-radius: 12px; padding: 3px 12px; min-height: 18px; }}"
            f"QComboBox:hover {{ background: {_c(t.control_hover)}; }}"
            f"QComboBox::drop-down {{ border: none; width: 16px; }}")


class ThemeWatcher(QObject):
    """Re-applies a themed stylesheet when the light/dark appearance of ``widget`` changes."""

    _EVENTS = (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange,
               QEvent.Type.ThemeChange)

    def __init__(self, widget: QWidget, build: Callable[[Theme], str]) -> None:
        super().__init__(widget)
        self._widget = widget
        self._build = build
        self._dark: bool | None = None
        widget.installEventFilter(self)
        self.refresh()

    def refresh(self) -> None:
        theme = current_theme()
        if theme.dark != self._dark:
            self._dark = theme.dark
            self._widget.setStyleSheet(self._build(theme))

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() in self._EVENTS:
            self.refresh()
        return False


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
