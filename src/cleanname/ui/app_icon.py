"""Application icon: ``packaging/CleanName.icns`` (source tree) or the copy bundled by PyInstaller."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QIcon

ICON_NAME = "CleanName.icns"


def icon_path() -> Path | None:
    """Path of the .icns file, or None when it cannot be found."""
    candidates = [Path(__file__).resolve().parents[3] / "packaging" / ICON_NAME]
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.insert(0, Path(bundle) / ICON_NAME)
    return next((p for p in candidates if p.is_file()), None)


def load_app_icon() -> QIcon | None:
    path = icon_path()
    if path is None:
        return None
    icon = QIcon(str(path))
    return None if icon.isNull() else icon
