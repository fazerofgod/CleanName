"""Render offscreen screenshots of the main window (never shows a window on screen).

Usage: ``QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/ui_screenshot.py``

Output: ``build/screenshots/{clean,rename,organize,details}.png``. The window is built at
1280x800 and rendered with ``QWidget.grab()``; the offscreen platform never maps a window, so
nothing appears on screen. A temporary CLEANNAME_HOME and temporary library roots are used.
"""

from __future__ import annotations

import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import sys  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

TREE = [
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.nfo",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Subs/English.srt",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Sample/the.matrix.1999.sample.mkv",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Featurettes/Visual.Effects.mkv",
    "downloads/Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX.HEVC.TrueHD.7.1-GROUP.mkv",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.en.srt",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv",
    "downloads/House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv",
    "downloads/[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv",
    "downloads/Film.Title.2023.1080p.BluRay.x265-GROUP.fr.srt",
    "downloads/notes.txt",
    "library/Movies/",
    "library/TV Shows/Breaking Bad (2008)/",
]


def _wait_idle(window, app, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while window.is_busy:
        app.processEvents()
        time.sleep(0.01)
        if time.monotonic() > deadline:
            raise TimeoutError("analysis did not finish")
    for _ in range(5):
        app.processEvents()


def _grab(window, app, path: Path) -> None:
    for _ in range(5):
        app.processEvents()
    pixmap = window.grab()
    if not pixmap.save(str(path)):
        raise OSError(f"cannot write {path}")
    print(path)


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="cleanname-shots-"))
    os.environ["CLEANNAME_HOME"] = str(work / "home")
    for rel in TREE:
        target = work / rel
        if rel.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()

    from PySide6.QtWidgets import QApplication

    from cleanname.core.config import Settings
    from cleanname.core.models import Mode
    from cleanname.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["cleanname-shots"])
    settings = Settings()
    settings.roots.movies = str(work / "library/Movies")
    settings.roots.tv = str(work / "library/TV Shows")
    window = MainWindow(settings)
    window.resize(1280, 800)

    out = ROOT / "build" / "screenshots"
    out.mkdir(parents=True, exist_ok=True)

    window.add_paths([work / "downloads"])
    _wait_idle(window, app)
    _grab(window, app, out / "clean.png")

    for mode, name in ((Mode.RENAME, "rename"), (Mode.ORGANIZE, "organize")):
        window.set_mode(mode)
        _wait_idle(window, app)
        _grab(window, app, out / f"{name}.png")

    window.set_mode(Mode.CLEAN)
    _wait_idle(window, app)
    window.dock.setVisible(True)
    for row in range(window.proxy.rowCount()):
        item = window.proxy.index(row, 0).data(window_role())
        if item.source.name.startswith("Breaking.Bad.S02E03"):
            window.table.selectRow(row)
            break
    _grab(window, app, out / "details.png")
    window.close()
    return 0


def window_role():
    from cleanname.ui.table_model import ItemRole

    return ItemRole


if __name__ == "__main__":
    raise SystemExit(main())
