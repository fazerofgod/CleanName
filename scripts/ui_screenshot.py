"""Render offscreen screenshots of the main window (never shows a window on screen).

Usage: ``QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/ui_screenshot.py``

Output: ``build/screenshots/{files,folders,shortcuts,after_apply}.png``. The window is built at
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
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Subs/French.srt",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Sample/the.matrix.1999.sample.mkv",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Featurettes/Visual.Effects.mkv",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Gag Reel.mkv",
    "downloads/Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX.HEVC.TrueHD.7.1-GROUP.mkv",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.en.srt",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv",
    "downloads/House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv",
    "library/The Matrix (1999)/The Matrix (1999).mkv",
]


def _wait_idle(window, app, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while window.is_busy:
        app.processEvents()
        time.sleep(0.01)
        if time.monotonic() > deadline:
            raise TimeoutError("task did not finish")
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
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(rel.encode())

    from PySide6.QtWidgets import QApplication

    from cleanname.core.config import Settings
    from cleanname.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["cleanname-shots"])
    window = MainWindow(Settings(), state_path=work / "home" / "ui_state.json")
    window.resize(1280, 800)
    window.splitter.setSizes([260, 1020])

    out = ROOT / "build" / "screenshots"
    out.mkdir(parents=True, exist_ok=True)

    window.add_shortcuts([work / "downloads", work / "library"])
    window.verify()
    _wait_idle(window, app)
    _grab(window, app, out / "shortcuts.png")

    matrix = next(i for i in window.model.top_level_items() if i.source.name.startswith("The.Matrix"))
    window.tree.expand(window.proxy.mapFromSource(window.model.index_of(matrix)))
    window.tree.setCurrentIndex(window.proxy.mapFromSource(window.model.index_of(matrix)))
    _grab(window, app, out / "files.png")

    window.set_view("folders")
    _grab(window, app, out / "folders.png")

    window.set_view("files")
    window.apply()
    _wait_idle(window, app)
    _grab(window, app, out / "after_apply.png")
    window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
