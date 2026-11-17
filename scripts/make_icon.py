"""Draw the CleanName icon (QPainter, offscreen) and build ``packaging/CleanName.icns``.

Usage: ``QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/make_icon.py``

Steps: 1024 px PNG -> ``build/CleanName.iconset`` (all required sizes) -> ``iconutil`` (macOS tool)
-> ``packaging/CleanName.icns``. Nothing is shown on screen; only ``build/`` and ``packaging/`` are written.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shutil  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
ICONSET = BUILD / "CleanName.iconset"
ICNS = ROOT / "packaging" / "CleanName.icns"
SIZE = 1024
# (file name, pixel size) required by iconutil
ICONSET_FILES = [
    ("icon_16x16.png", 16), ("icon_16x16@2x.png", 32), ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64), ("icon_128x128.png", 128), ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256), ("icon_256x256@2x.png", 512), ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]


def draw_icon(size: int = SIZE) -> QImage:
    """Rounded square, film strip with a check mark; muted slate blue and off-white."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 1024, size / 1024)

    # macOS-style margin (about 10%) around the rounded square
    square = QRectF(100, 100, 824, 824)
    grad = QLinearGradient(QPointF(0, 100), QPointF(0, 924))
    grad.setColorAt(0, QColor("#4a6076"))
    grad.setColorAt(1, QColor("#2f3f50"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(grad))
    p.drawRoundedRect(square, 185, 185)

    # film strip (off-white band tilted slightly) with sprocket holes
    p.save()
    p.translate(512, 512)
    p.rotate(-12)
    strip = QRectF(-330, -190, 660, 380)
    p.setBrush(QColor("#eef1f4"))
    p.drawRoundedRect(strip, 36, 36)
    p.setBrush(QColor("#4a6076"))
    hole_w, hole_h, gap = 46, 30, 26
    count = 8
    total = count * hole_w + (count - 1) * gap
    x0 = -total / 2
    for i in range(count):
        x = x0 + i * (hole_w + gap)
        p.drawRoundedRect(QRectF(x, -170, hole_w, hole_h), 8, 8)
        p.drawRoundedRect(QRectF(x, 140, hole_w, hole_h), 8, 8)
    # frame
    p.setBrush(QColor("#2f3f50"))
    p.drawRoundedRect(QRectF(-285, -120, 570, 240), 22, 22)
    p.restore()

    # check mark, centred on the frame
    path = QPainterPath()
    path.moveTo(375, 520)
    path.lineTo(472, 618)
    path.lineTo(660, 400)
    pen = QPen(QColor("#8fd0a6"), 70)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(path)
    p.end()
    return image


def build() -> Path:
    if shutil.which("iconutil") is None:
        raise SystemExit("iconutil not found (macOS only)")
    QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    master = draw_icon(SIZE)
    shutil.rmtree(ICONSET, ignore_errors=True)
    ICONSET.mkdir(parents=True)
    for name, px in ICONSET_FILES:
        scaled = master if px == SIZE else master.scaled(
            px, px, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if not scaled.save(str(ICONSET / name), "PNG"):
            raise SystemExit(f"cannot write {name}")
    ICNS.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["iconutil", "-c", "icns", str(ICONSET), "-o", str(ICNS)], check=True)
    return ICNS


if __name__ == "__main__":
    print(build())
