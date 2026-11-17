"""Palette-derived colours and compact metrics shared by the widgets (nothing decorative)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QLayout

from cleanname.core.models import ItemStatus

MARGIN = 8
SPACING = 6
ROW_HEIGHT = 22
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
