"""Folder picker: osascript arguments / output parsing and the wiring of Add Shortcut (offscreen)."""

from __future__ import annotations

from pathlib import Path

from cleanname.core.config import Settings
from cleanname.ui import folder_picker
from cleanname.ui.folder_picker import (
    applescript_string, is_cancel, osascript_args, parse_osascript_output,
)
from cleanname.ui.main_window import MainWindow


def test_parse_output_strips_slashes_and_empty_lines() -> None:
    out = "/Users/me/Movies/\n\n/Users/me/Shows\n/Users/me/Movies/\n/\n"
    assert parse_osascript_output(out) == [Path("/Users/me/Movies"), Path("/Users/me/Shows"), Path("/")]
    assert parse_osascript_output("") == []


def test_applescript_escaping_and_args() -> None:
    assert applescript_string('a"b\\c') == '"a\\"b\\\\c"'
    args = osascript_args('/tmp/we"ird')
    assert args[0] == "-e" and args.count("-e") == len(args) // 2
    assert 'default location (POSIX file "/tmp/we\\"ird")' in args[1]
    assert "with multiple selections allowed" in args[1]
    assert "return out" in args


def test_cancel_detection() -> None:
    assert is_cancel(1, "execution error: User canceled. (-128)")
    assert not is_cancel(1, "some other failure")


def test_folders_without_write_access_are_refused(tmp_path: Path, monkeypatch) -> None:
    good, locked = tmp_path / "good", tmp_path / "locked"
    good.mkdir()
    locked.mkdir(mode=0o555)
    said, got = [], []
    monkeypatch.setattr(folder_picker.QMessageBox, "warning", lambda parent, title, text: said.append(text))
    monkeypatch.setattr(folder_picker, "_use_qt", lambda: True)
    monkeypatch.setattr(folder_picker, "qt_dialog_folders", lambda parent, start: [good, locked])
    folder_picker.pick_folders(None, tmp_path, got.append)
    assert got == [[good]] and len(said) == 1 and str(locked) in said[0] and str(good) not in said[0]


def test_add_shortcut_dialog_adds_every_chosen_folder(qtbot, tmp_path: Path, monkeypatch) -> None:
    dirs = []
    for n in "abc":
        (tmp_path / n).mkdir()
        (tmp_path / n / "x.mkv").write_bytes(b"x")
        dirs.append(tmp_path / n)
    window = MainWindow(Settings(), state_path=tmp_path / "ui.json")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "reindex_shortcuts", lambda paths=None: None)
    monkeypatch.setattr(folder_picker, "pick_folders", lambda parent, start, cb: cb(dirs))
    window.add_shortcut_dialog()
    assert sorted(window.session.bookmarks) == sorted(str(d) for d in dirs)
    qtbot.waitUntil(lambda: not window.is_busy, timeout=30000)
