"""Render screenshots of the main window and of the scan sheet without ever showing a window.

Usage: ``.venv/bin/python scripts/ui_screenshot.py [--offscreen]``

By default the NATIVE platform (cocoa) is used, so the real macOS style is rendered; windows are
never ``show()``n, only ``grab()``bed (a brief Dock icon may appear). The light then the dark
appearance are forced with ``QStyleHints.setColorScheme``. With ``--offscreen`` (or when cocoa
cannot render without ``show()``) the offscreen platform is used instead: Fusion style and an
explicit dark palette for the dark shots.

Output in ``build/screenshots/``: files_light, files_dark, folders_dark, header_light, header_dark,
empty_dark, menu_dark, new_items_dark, scan_dialog, scan_done_dark (real end of a Verify) and
drop_done_dark (real end of a drag-and-drop add) and shortcut_filter_dark (a shortcut selected).
Step 6 adds sizes_dark, sizes_light and sizes_zoom_dark (the « Sizes » sunburst, sparse files with realistic sizes). Step 5 adds startup_banner_dark (launch banner). Step 10b adds cleanup_dark (candidate tree), cleanup_report_dark and settings_cleanup_dark.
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
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Subs/und.srt",  # language "und" (bug of step 9)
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
    dialog.deleteLater()


def _banner_shot(app, work: Path, out: Path) -> None:
    """The non-modal launch banner above the DropZone (real index walks: baseline, then news)."""
    from cleanname.core.config import Settings
    from cleanname.ui.main_window import MainWindow

    shortcuts = [work / "downloads", work / "library"]
    first = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts]), state_path=work / "home" / "ui_b1.json")
    first.run_startup_verify()
    while first._startup_check:
        app.processEvents()
        time.sleep(0.02)
    first.close()
    for rel in ("library/Dune (2021)/Dune (2021).mkv", "library/Dune (2021)/Dune (2021).srt",
                "library/Oppenheimer.2023.1080p.WEB-DL-GRP.mkv"):
        target = work / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")
    win = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts]), state_path=work / "home" / "ui_b2.json")
    win.resize(1280, 800)
    win.run_startup_verify()
    while win._startup_check:
        app.processEvents()
        time.sleep(0.02)
    print("banner:", win.banner.label.text())
    _grab(win, app, out / "startup_banner_dark.png")
    win.close()


def _extra_shots(dark, app, work: Path, out: Path) -> None:
    """Empty window, ☰ menu, « New items detected » and the real end of a drag-and-drop add."""
    from cleanname.core.config import Settings
    from cleanname.ui.main_window import MainWindow
    from cleanname.ui.new_items_dialog import NewItemsDialog

    empty = MainWindow(Settings(), state_path=work / "home" / "ui_state_empty.json")
    empty.resize(1280, 800)
    empty.add_shortcuts([work / "downloads", work / "library"])
    _grab(empty, app, out / "empty_dark.png")
    menu = empty.header_menu
    menu.resize(menu.sizeHint())
    _grab(menu, app, out / "menu_dark.png")
    empty.close()

    new = {str(work / "downloads"): [f"Show.S01E{n:02d}.1080p.WEB-DL-GRP.mkv" for n in range(1, 61)],
           str(work / "library"): ["The.Matrix.1999.1080p.BluRay.x264-GROUP", "Dune.2021.2160p-GRP.mkv"]}
    dialog = NewItemsDialog(new, dark)
    dialog.resize(560, 460)
    _grab(dialog, app, out / "new_items_dark.png")
    dialog.deleteLater()

    drop = MainWindow(Settings(), state_path=work / "home" / "ui_state_drop.json")
    drop.resize(1280, 800)
    drop.add_paths([work / "downloads"])  # what a drop does
    _wait_idle(drop, app)
    boxes = [w for w in app.topLevelWidgets() if w.isWindow() and w is not drop and w.isVisible()]
    print("other windows after the drop:", [type(w).__name__ for w in boxes])
    if drop._scan_dialog is not None:
        _grab(drop._scan_dialog, app, out / "drop_done_dark.png")
        drop._scan_dialog.accept()
    drop.close()


def _cleanup_shots(app, work: Path, out: Path, dark: bool = True) -> None:
    """Clean Directory (tree, then report) and Settings > Cleanup, on a throw-away tree."""
    from PySide6.QtCore import Qt

    from cleanname.core.config import Settings
    from cleanname.core.history import HistoryStore
    from cleanname.core.session import Session
    from cleanname.ui.cleanup_dialog import CleanupDialog
    from cleanname.ui.preferences_dialog import PreferencesDialog

    root = work / "cleanup" / "Dune.Part.Two.2024.2160p.UHD.BluRay-GROUP"
    files = {"Dune.Part.Two.2024.mkv": 400_000, "Dune.Part.Two.2024.nfo": 2_300, "RARBG.url": 120,
             "Thumbs.db": 18_000, "release.sfv": 300, "download.log": 4_200, "Subs/English.srt": 900,
             "poster.jpg": 52_000, "Screenshots/shot1.png": 220_000, "Screenshots/shot2.png": 210_000,
             "Sample/dune.sample.mkv": 8_000, "Visit-us.txt": 150, "Big.Sample.mkv": 90_000}
    old = time.time() - 86400
    for rel, size in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        os.utime(p, (old, old))
    session = Session(Settings())
    dialog = CleanupDialog(session, HistoryStore(), roots=[root], confirm=lambda *_: True)
    dialog.resize(1060, 720)
    dialog.start_detection()
    deadline = time.monotonic() + 30
    while dialog.state != "ready" and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    dialog.show_protected_check.setChecked(True)
    dialog.tree.expandAll()
    # a partially checked category (tri-state): check one file of a category, uncheck its sibling
    for i in range(dialog.tree.topLevelItemCount()):
        for j in range(dialog.tree.topLevelItem(i).childCount()):
            cat = dialog.tree.topLevelItem(i).child(j)
            if cat.childCount() >= 2:
                cat.child(0).setCheckState(0, Qt.CheckState.Checked)
                cat.child(1).setCheckState(0, Qt.CheckState.Unchecked)
    dialog.refresh_summary()
    if not dark:
        _grab(dialog, app, out / "cleanup_light.png")
        dialog.deleteLater()
        return
    _grab(dialog, app, out / "cleanup_dark.png")
    dialog.clean_button.click()
    while dialog.state != "report" and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    _grab(dialog, app, out / "cleanup_report_dark.png")
    dialog.done_button.click()
    dialog.deleteLater()
    prefs = PreferencesDialog(Settings(), neurelease_available=False)
    prefs.resize(880, 620)
    prefs.tabs.setCurrentIndex(prefs.tabs.count() - 1)
    _grab(prefs, app, out / "settings_cleanup_dark.png")
    prefs.deleteLater()


def _sparse(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.truncate(size)  # sparse file: a realistic size without using the disk


def _sizes_library(work: Path) -> list[Path]:
    """Movies, TV shows, downloads and music shortcuts (sizes in bytes, files are sparse)."""
    gb, mb = 1024**3, 1024**2
    root = work / "sizes"
    films = {"Dune Part Two (2024)": 58, "Oppenheimer (2023)": 41, "The Matrix (1999)": 14, "Blade Runner 2049 (2017)": 33,
             "Interstellar (2014)": 36, "Inception (2010)": 19, "Parasite (2019)": 12, "Mad Max Fury Road (2015)": 27,
             "Arrival (2016)": 9, "Alien (1979)": 7, "Heat (1995)": 11, "Whiplash (2014)": 6}
    for name, size in films.items():
        folder = root / "Movies" / name
        _sparse(folder / f"{name}.mkv", int(size * gb))
        _sparse(folder / f"{name}.en.srt", 90_000)
        _sparse(folder / "poster.jpg", 2 * mb)
        _sparse(folder / "Extras" / "Making of.mkv", int(size * gb * 0.08))
        _sparse(folder / "Extras" / "Trailer.mkv", 300 * mb)
    shows = {"Breaking Bad": (5, 9, 4), "House of the Dragon": (2, 8, 5), "The Wire": (5, 10, 3),
             "Severance": (2, 9, 3), "Succession": (4, 10, 2), "Chernobyl": (1, 5, 5)}
    for show, (seasons, eps, gb_per) in shows.items():
        for season in range(1, seasons + 1):
            for ep in range(1, eps + 1):
                base = root / "TV Shows" / show / f"Season {season:02d}"
                _sparse(base / f"{show} - S{season:02d}E{ep:02d}.mkv", int(gb_per * gb * 0.9))
                _sparse(base / f"{show} - S{season:02d}E{ep:02d}.srt", 70_000)
    downloads = {"Ubuntu-24.04-desktop-amd64.iso": 6 * gb, "Xcode_16.xip": 3 * gb, "backup-2024.zip": 2 * gb,
                 "Holiday videos/IMG_0001.mov": 1 * gb, "Holiday videos/IMG_0002.mov": gb // 2,
                 "Papers/thesis.pdf": 24 * mb, "Papers/notes.docx": 3 * mb, "installer.dmg": 900 * mb,
                 "The.Batman.2022.1080p.WEB-DL-GRP.mkv": 4 * gb}
    for rel, size in downloads.items():
        _sparse(root / "Downloads" / rel, size)
    albums = {"Daft Punk - Discovery": 14, "Radiohead - OK Computer": 12, "Massive Attack - Mezzanine": 11}
    for album, tracks in albums.items():
        for n in range(1, tracks + 1):
            _sparse(root / "Music" / album / f"{n:02d} Track.flac", 28 * mb)
    return [root / "Movies", root / "TV Shows", root / "Downloads", root / "Music"]


def _sizes_shots(app, work: Path, out: Path, *, dark: bool) -> None:
    """The Sizes view on a realistic library (real index walk); dark also gets the zoomed shot."""
    from cleanname.core.config import Settings
    from cleanname.ui.main_window import MainWindow

    shortcuts = _sizes_library(work) if not (work / "sizes").exists() else [
        work / "sizes" / n for n in ("Movies", "TV Shows", "Downloads", "Music")]
    window = MainWindow(Settings(), state_path=work / "home" / f"ui_sizes_{dark}.json")
    window.resize(1280, 800)
    window.splitter.setSizes([260, 1020])
    window.sizes.chart.animated = False
    window.add_shortcuts(shortcuts)
    for folder in shortcuts:
        window.session.library_index.index_shortcut(folder)
    window.shortcuts.select_path(None)  # Sizes is disabled on Drop, where the app opens
    window.set_view("sizes")
    deadline = time.monotonic() + 30
    while window.sizes.state != "content" and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    print("sizes:", window.sizes.state, window.sizes.info_label.text())
    suffix = "dark" if dark else "light"
    _grab(window, app, out / f"sizes_{suffix}.png")
    if dark:
        chart = window.sizes.chart
        tv = next(c for c in chart.current.children if c.name == "TV Shows")
        chart.zoom_into(tv)
        bb = next(c for c in tv.children if c.name == "Breaking Bad")
        chart.zoom_into(bb)
        arcs = [a for a in chart.arcs if a.depth == 1]
        window.sizes.list.set_highlight(0)
        chart.set_highlight_row(0)
        _grab(window, app, out / "sizes_zoom_dark.png")
        print("zoom path:", [n.name for n in chart.stack], len(arcs), "arcs on ring 1")
    window.close()


def _nav_shots(app, work: Path, out: Path) -> None:
    """nav_drop_dark (the app opens on Drop), nav_shortcut_dark (full content of a shortcut), header_icons_dark."""
    from cleanname.core.config import Settings
    from cleanname.ui.main_window import MainWindow

    mixed = work / "mixed"  # compliant movies and releases to rename side by side
    for rel in ("Heat (1995)/Heat (1995).mkv", "The Matrix (1999)/The Matrix (1999).mkv",
                "Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX-GROUP/Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX-GROUP.mkv",
                "Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX-GROUP/Dune.Part.Two.2024.2160p.UHD.BluRay.REMUX-GROUP.en.srt",
                "Oppenheimer.2023.1080p.WEB-DL-GROUP.mkv"):
        (mixed / rel).parent.mkdir(parents=True, exist_ok=True)
        (mixed / rel).write_bytes(rel.encode())
    _set_scheme(app, dark=True)
    window = MainWindow(Settings(bookmarks=[str(mixed), str(work / "library")]),
                        state_path=work / "home" / "ui_state_nav.json")
    window.resize(1280, 800)
    window.splitter.setSizes([260, 1020])
    _grab(window, app, out / "nav_drop_dark.png")
    window.shortcuts.select_path(str(mixed))  # first selection loads it by itself
    _wait_idle(window, app)
    if window._scan_dialog is not None:
        window._scan_dialog.accept()
    window.tree.expandAll()
    _grab(window, app, out / "nav_shortcut_dark.png")
    _grab(window.header, app, out / "header_icons_dark.png")
    window.set_view("actions")
    _wait_idle(window, app)
    _grab(window, app, out / "actions_dark.png")
    window.set_view("files")
    _wait_idle(window, app)
    # check boxes: a few rows unchecked, Apply shows the remaining count
    from PySide6.QtCore import QModelIndex, Qt

    def rows(parent=QModelIndex()):
        for r in range(window.proxy.rowCount(parent)):
            index = window.proxy.index(r, 0, parent)
            yield index
            yield from rows(index)

    for index in rows():
        name = window.model.node_item(window.proxy.mapToSource(index)).source.name
        if name.startswith("Oppenheimer"):
            window.proxy.setData(index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    _grab(window, app, out / "checkboxes_dark.png")
    window.close()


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

    def build(dark: bool, shot_sheet: bool = False):
        # a fresh window per appearance: a window that is never shown does not follow palette changes
        _set_scheme(app, dark=dark)
        window = MainWindow(Settings(), state_path=work / "home" / f"ui_state_{dark}.json")
        window.resize(1280, 800)
        window.splitter.setSizes([260, 1020])
        window.add_shortcuts([work / "downloads", work / "library", work / "gone"])
        window.verify()
        _wait_idle(window, app)
        if window._scan_dialog is not None:
            if shot_sheet:
                _grab(window._scan_dialog, app, out / "scan_done_dark.png")
            window._scan_dialog.accept()
        for widget in app.topLevelWidgets():
            if widget is not window and widget.isVisible():
                print("other window after the Verify:", type(widget).__name__, widget.windowTitle())
        matrix = next(i for i in window.model.top_level_items() if i.source.name.startswith("The.Matrix"))
        window.tree.expand(window.proxy.mapFromSource(window.model.index_of(matrix)))
        window.tree.setCurrentIndex(window.proxy.mapFromSource(window.model.index_of(matrix)))
        return window

    light = build(False)
    _grab(light, app, out / "files_light.png")
    _grab(light, app, out / "header_light.png")
    light.close()
    dark = build(True, shot_sheet=True)
    _grab(dark, app, out / "files_dark.png")
    _grab(dark, app, out / "header_dark.png")
    dark.set_view("folders")
    _grab(dark, app, out / "folders_dark.png")
    dark.set_view("files")
    dark.shortcuts.select_path(str(work / "downloads"))
    _grab(dark, app, out / "shortcut_filter_dark.png")
    dark.shortcuts.select_path(None)
    _nav_shots(app, work, out)
    _set_scheme(app, dark=True)
    _scan_shots(dark, app, work, out)
    _extra_shots(dark, app, work, out)
    _banner_shot(app, work, out)
    _cleanup_shots(app, work, out)
    _sizes_shots(app, work, out, dark=True)
    _set_scheme(app, dark=False)
    _cleanup_shots(app, work, out, dark=False)
    _sizes_shots(app, work, out, dark=False)
    dark.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
