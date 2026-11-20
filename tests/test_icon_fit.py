"""Header icons: fitted and centred inside about 55 % of the control height."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSizeF
from PySide6.QtGui import QColor, QImage, QPainter

from cleanname.ui import style


def test_fit_icon_rect_keeps_aspect_and_centres() -> None:
    rect = QRectF(10, 10, 16, 16)
    fitted = style.fit_icon_rect(rect, QSizeF(40, 20))
    assert (fitted.width(), fitted.height()) == (16, 8)
    assert fitted.center().x() == rect.center().x() - 0.5 or abs(fitted.center().x() - rect.center().x()) <= 1
    assert abs(fitted.center().y() - rect.center().y()) <= 1


def test_glyph_stays_within_60_percent_of_the_button(qapp) -> None:
    height = 32
    image = QImage(60, height, QImage.Format.Format_ARGB32)
    image.fill(0)
    p = QPainter(image)
    style.paint_glyph(p, "refresh", QRectF(0, 0, 60, height).center(), QColor("#ff0000"),
                      box=round(height * 0.55))
    p.end()
    xs, ys = [], []
    for y in range(height):
        for x in range(60):
            if image.pixelColor(x, y).alpha() > 0:
                xs.append(x)
                ys.append(y)
    assert xs and max(ys) - min(ys) + 1 <= height * 0.6
    assert abs((min(xs) + max(xs)) / 2 - 30) <= 2 and abs((min(ys) + max(ys)) / 2 - 16) <= 2
