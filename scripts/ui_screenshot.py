"""Render screenshots of the main window and of the scan sheet without ever showing a window.

Usage: ``.venv/bin/python scripts/ui_screenshot.py [--offscreen]``

By default the NATIVE platform (cocoa) is used, so the real macOS style is rendered; windows are
never ``show()``n, only ``grab()``bed (a brief Dock icon may appear). The light then the dark
appearance are forced with ``QStyleHints.setColorScheme``. With ``--offscreen`` (or when cocoa
cannot render without ``show()``) the offscreen platform is used instead: Fusion style and an
explicit dark palette for the dark shots.

Output: ``build/screenshots/{files_light,files_dark,folders_dark,scan_dialog,scan_done}.png``.
A temporary CLEANNAME_HOME and temporary folders are used.
"""

from __future__ import annotations

import os

if "--offscreen" in __import__("sys").argv:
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
    for _ in range(8):
        app.processEvents()
    pixmap = window.grab()
    if pixmap.isNull() or not pixmap.save(str(path)):
        raise OSError(f"cannot write {path}")
    print(path)


def _set_scheme(app, dark: bool) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPalette

    hints = app.styleHints()
    if app.platformName() == "offscreen":
        palette = QPalette()
        if dark:
            palette.setColor(QPalette.ColorRole.Window, QColor("#1e1e1e"))
            palette.setColor(QPalette.ColorRole.WindowText, QColor("#eeeeee"))
            palette.setColor(QPalette.ColorRole.Base, QColor("#262626"))
            palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#2c2c2c"))
            palette.setColor(QPalette.ColorRole.Text, QColor("#eeeeee"))
            palette.setColor(QPalette.ColorRole.Button, QColor("#333333"))
            palette.setColor(QPalette.ColorRole.ButtonText, QColor("#eeeeee"))
        app.setPalette(palette)
    else:
        hints.setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
    for _ in range(10):
        app.processEvents()


def _scan_shots(window, app, work: Path, out: Path) -> None:
    from cleanname.ui.scan_dialog import PHASE_SCANNING, ScanDialog

    dialog = ScanDialog("Verifying Shortcuts", window)
    dialog.resize(600, 460)
    entries = []
    for movie in ("The Matrix", "Dune Part Two", "Breaking Bad", "House of the Dragon"):
        entries.append((f"{movie.replace(' ', '.')}.1080p.BluRay.x264-GROUP", True))
        for n in range(1, 9):
            entries.append((f"{movie.replace(' ', '.')}.S01E0{n}.1080p.BluRay.x264-GROUP.mkv", False))
    dialog.set_phase(PHASE_SCANNING)
    dialog.set_current_path(str(work / "downloads" / "Breaking.Bad.S02.1080p.BluRay.x264-GROUP"))
    dialog.add_entries(entries)
    dialog.set_counters(4, 32, 28)
    dialog.set_progress(0, 0)
    _grab(dialog, app, out / "scan_dialog.png")
    dialog.finish("Verified 2 shortcuts · 32 files scanned · 4 to rename · 1 already compliant · 0 skipped",
                  ["Missing shortcut: /Volumes/Films"])
    _grab(dialog, app, out / "scan_done.png")
    dialog.deleteLater()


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
    print(f"platform: {app.platformName()}")
    out = ROOT / "build" / "screenshots"
    out.mkdir(parents=True, exist_ok=True)

    def build(dark: bool):
        # a fresh window per appearance: a window that is never shown does not follow palette changes
        _set_scheme(app, dark=dark)
        window = MainWindow(Settings(), state_path=work / "home" / f"ui_state_{dark}.json")
        window.resize(1280, 800)
        window.splitter.setSizes([260, 1020])
        window.add_shortcuts([work / "downloads", work / "library"])
        window.verify()
        _wait_idle(window, app)
        if window._scan_dialog is not None:
            window._scan_dialog.accept()
        matrix = next(i for i in window.model.top_level_items() if i.source.name.startswith("The.Matrix"))
        window.tree.expand(window.proxy.mapFromSource(window.model.index_of(matrix)))
        window.tree.setCurrentIndex(window.proxy.mapFromSource(window.model.index_of(matrix)))
        return window

    light = build(False)
    _grab(light, app, out / "files_light.png")
    light.close()
    dark = build(True)
    _grab(dark, app, out / "files_dark.png")
    dark.set_view("folders")
    _grab(dark, app, out / "folders_dark.png")
    dark.set_view("files")
    _scan_shots(dark, app, work, out)
    dark.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
