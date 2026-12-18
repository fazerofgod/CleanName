"""NAS shortcuts that are offline: cached contents, no wipe, no re-scan on click, checks at Apply."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cleanname.core import volumes
from cleanname.core.config import Settings
from cleanname.core.history import HistoryStore
from cleanname.core.library_index import STATUS_MISSING, LibraryIndex
from cleanname.core.models import ItemStatus
from cleanname.core.session import MSG_CHANGED, MSG_MISSING, Session
from cleanname.core.shortcut_state import (
    ShortcutRecord, load_shortcut_state, save_shortcut_state)
from cleanname.ui.main_window import MainWindow
from test_inplace import DUNE, HOUSE, MATRIX, build, item_of, verified

SMB = "//user@nas._smb._tcp.local/Films"


# -- core.volumes ---------------------------------------------------------------------------------
def test_mount_url_from_cases() -> None:
    assert volumes.mount_url_from("smbfs", SMB) == "smb://user@nas._smb._tcp.local/Films"
    assert volumes.mount_url_from("afpfs", "//user@nas.local/Media") == "afp://user@nas.local/Media"
    assert volumes.mount_url_from("nfs", "nas.local:/export/films") == "nfs://nas.local/export/films"
    assert volumes.mount_url_from("apfs", "/dev/disk3s1") is None
    assert volumes.mount_url_from("hfs", "/dev/disk2s2") is None
    assert volumes.mount_url_from("smbfs", "") is None


def test_parse_mount_output() -> None:
    text = (f"{SMB} on /Volumes/Films (smbfs, nodev, nosuid, mounted by user)\n"
            "/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
            "nas.local:/export on /Volumes/Export (nfs, nodev)\n"
            "garbage line\n")
    table = volumes.parse_mount_output(text)
    assert table["/Volumes/Films"] == ("smbfs", SMB)
    assert table["/"] == ("apfs", "/dev/disk3s1s1")
    assert table["/Volumes/Export"] == ("nfs", "nas.local:/export")
    assert len(table) == 3


def test_volume_root_and_availability(tmp_path: Path) -> None:
    assert volumes.volume_root("/Volumes/Films/a/b") == Path("/Volumes/Films")
    assert volumes.volume_root(tmp_path) is None and volumes.volume_root("/Volumes") is None
    assert volumes.is_available(tmp_path) and not volumes.is_available(tmp_path / "nope")
    assert volumes.is_available(tmp_path, os.stat(tmp_path).st_dev)
    assert not volumes.is_available(tmp_path, os.stat(tmp_path).st_dev + 1)
    assert not volumes.is_available("/Volumes/definitely-not-mounted-cleanname/x")


def test_try_remount_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    seen: list[list[str]] = []

    def run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert volumes.try_remount('smb://u@h/"x"') is True
    assert seen[0][:2] == ["osascript", "-e"] and '\\"x\\"' in seen[0][2]

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("osascript", 1)

    monkeypatch.setattr(subprocess, "run", boom)
    assert volumes.try_remount("smb://u@h/x") is False


def test_record_json_is_backward_compatible(tmp_path: Path) -> None:
    file = tmp_path / "s.json"
    file.write_text('{"version": 1, "shortcuts": {"/a": {"to_rename": 2, "missing": true}}}')
    old = load_shortcut_state(file).get("/a")
    assert old.mount_url is None and old.dev is None and old.to_rename == 2
    state = load_shortcut_state(file)
    state.set("/a", ShortcutRecord(mount_url="smb://u@h/s", dev=7))
    save_shortcut_state(state, file)
    again = load_shortcut_state(file).get("/a")
    assert (again.mount_url, again.dev) == ("smb://u@h/s", 7)


# -- anti-wipe guards -----------------------------------------------------------------------------
def test_empty_stale_mountpoint_does_not_wipe_the_index(tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    (lib / "a").mkdir(parents=True)
    (lib / "a" / "one.mkv").write_bytes(b"x")
    index = LibraryIndex(tmp_path / "idx.sqlite")
    assert index.index_shortcut(lib).complete
    assert index.entry_count(lib) == 2
    (lib / "a" / "one.mkv").unlink()
    (lib / "a").rmdir()  # the folder exists but lists nothing: a stale mountpoint
    result = index.index_shortcut(lib)
    assert result.status == STATUS_MISSING and not result.complete
    assert index.entry_count(lib) == 2
    index.close()


def test_offline_origin_keeps_items_and_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    session.save_analysis_cache([str(dl)])
    rows = len(session.analysis_cache.load(str(dl), session.cache_fingerprint()))
    count = len(session.items)
    monkeypatch.setattr(volumes, "is_available", lambda path, dev=None: False)
    for path in sorted(dl.rglob("*"), reverse=True):  # the mount looks empty
        path.unlink() if path.is_file() else path.rmdir()
    assert not session.prune_missing() and len(session.items) == count
    session.save_analysis_cache([str(dl)])
    assert len(session.analysis_cache.load(str(dl), session.cache_fingerprint())) == rows
    result = session.verify()
    assert result.missing == [str(dl)] and len(session.items) == count


def test_load_cached_lists_offline_items_without_disk_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl = build(tmp_path / "root")
    first = verified(tmp_path, dl)
    first.save_analysis_cache([str(dl)])
    expected = {i.source for i in first.items}
    monkeypatch.setattr(volumes, "is_available", lambda path, dev=None: False)
    monkeypatch.setattr(os.path, "realpath", lambda *a, **k: pytest.fail("realpath on a cached item"))
    second = Session(Settings(), settings_file=tmp_path / "settings.json")
    second.set_bookmarks([dl])
    assert second.load_cached([str(dl)]) == [str(dl)]
    assert {i.source for i in second.items} == expected


# -- Apply compares the disk with what the app knows ----------------------------------------------
def test_apply_skips_changed_and_missing_files(tmp_path: Path) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    session.refresh_plan()
    dune = item_of(session, dl / DUNE)
    house = item_of(session, dl / HOUSE)
    assert dune.size is not None and dune.mtime is not None
    with open(dl / DUNE, "ab") as fh:
        fh.write(b"more")  # size and mtime changed behind the app's back
    (dl / HOUSE).unlink()
    report = session.apply(HistoryStore(tmp_path / "history"))
    assert (dl / DUNE).exists()  # untouched
    assert not (dl / MATRIX).exists() and (dl / "The Matrix (1999)" / "The Matrix (1999).mkv").exists()
    assert report.summary()["done"] > 0 and report.summary()["failed"] == 0
    assert set(report.preflight_skipped) == {str(dl / DUNE), str(dl / HOUSE)}
    dune, house = item_of(session, dl / DUNE), item_of(session, dl / HOUSE)
    assert dune.status is ItemStatus.CONFLICT and MSG_CHANGED in dune.errors
    assert house.status is ItemStatus.CONFLICT and MSG_MISSING in house.errors
    session.refresh_plan()  # the markers survive another analysis / plan
    assert MSG_CHANGED in item_of(session, dl / DUNE).errors
    session.verify()  # verified again: the markers are cleared and the vanished file leaves the list
    assert not session.apply_alerts
    assert MSG_CHANGED not in item_of(session, dl / DUNE).errors
    assert not any(i.source == dl / HOUSE for i in session.items)


def test_apply_leaves_offline_items_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    session.refresh_plan()
    monkeypatch.setattr(volumes, "is_available", lambda path, dev=None: False)
    report = session.apply(HistoryStore(tmp_path / "history"))
    assert report.summary()["done"] == 0 and report.preflight_skipped
    assert set(report.preflight_skipped.values()) == {"Volume offline"}
    assert (dl / MATRIX).exists()


def test_failed_operations_are_written_on_the_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cleanname.core import fsops

    dl = build(tmp_path / "root")
    session = verified(tmp_path, dl)
    session.refresh_plan()
    def boom(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(fsops, "rename_no_replace", boom)
    report = session.apply(HistoryStore(tmp_path / "history"))
    failed = [r for r in report.results if r.state.value == "failed"]
    assert failed
    row = item_of(session, failed[0].source)
    assert row.status is ItemStatus.FAILED and any("boom" in e for e in row.errors)


# -- window ---------------------------------------------------------------------------------------
LIB_FILES = ("Dune.2021.2160p.BluRay-GRP/Dune.2021.2160p.BluRay-GRP.mkv", "The Matrix (1999)/The Matrix (1999).mkv")


def _lib(root: Path, name: str) -> Path:
    for rel in LIB_FILES:
        (root / name / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / name / rel).write_bytes(b"x")
    return root / name


def _window(qtbot, tmp_path: Path, shortcuts: list[Path]) -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(p) for p in shortcuts]), state_path=tmp_path / "ui.json",
                     shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    return win


def _cached_window(qtbot, tmp_path: Path, shortcuts: list[Path]) -> None:
    first = _window(qtbot, tmp_path, shortcuts)
    for path in shortcuts:
        first.shortcuts.select_path(str(path))
        qtbot.waitUntil(lambda p=path: not first.is_busy and str(p) in first.session.loaded_origins)
    first.close()


def test_launch_with_offline_shortcut_lists_the_cache_and_remounts_once(qtbot, tmp_path: Path, monkeypatch) -> None:
    a = _lib(tmp_path, "a")
    _cached_window(qtbot, tmp_path, [a])
    state = load_shortcut_state(tmp_path / "sc.json")
    state.get(str(a)).mount_url = "smb://user@nas.local/Films"
    save_shortcut_state(state, tmp_path / "sc.json")
    monkeypatch.setattr(volumes, "is_available", lambda path, dev=None: not str(path).startswith(str(a)))
    remounts: list[str] = []
    monkeypatch.setattr(volumes, "try_remount", lambda url, timeout=20: remounts.append(url) or False)
    monkeypatch.setattr(Session, "verify", lambda *a, **k: pytest.fail("no verify on an offline launch"))
    win = _window(qtbot, tmp_path, [a])
    qtbot.waitUntil(lambda: not win.is_busy and str(a) in win.session.loaded_origins)
    assert {i.source.name for i in win.session.items if not i.is_dir} >= {Path(LIB_FILES[1]).name}
    assert win.shortcuts.is_missing(str(a))  # the "offline" pill
    assert remounts == ["smb://user@nas.local/Films"]
    win.shortcuts.select_path(str(a))
    win.show()
    qtbot.waitUntil(lambda: win.offline_bar.isVisibleTo(win))
    assert "offline" in win.offline_bar.label.text()
    assert not win.apply_button.isEnabled()
    n = len(win.session.items)
    win.volumes.recheck_unavailable()
    assert len(win.session.items) == n
    assert remounts == ["smb://user@nas.local/Films"]  # a recheck never remounts again


def test_availability_back_clears_offline(qtbot, tmp_path: Path, monkeypatch) -> None:
    a = _lib(tmp_path, "a")
    _cached_window(qtbot, tmp_path, [a])
    state = {"up": False}
    monkeypatch.setattr(volumes, "is_available", lambda path, dev=None: state["up"] or not str(path).startswith(str(a)))
    win = _window(qtbot, tmp_path, [a])
    qtbot.waitUntil(lambda: not win.is_busy and str(a) in win.session.loaded_origins)
    win.shortcuts.select_path(str(a))
    win.show()
    qtbot.waitUntil(lambda: win.offline_bar.isVisibleTo(win))
    record = win.shortcut_state.get(str(a))
    record.missing = True  # a verification flagged it while it was offline
    state["up"] = True
    win.volumes.recheck_unavailable()
    assert not win.shortcuts.is_missing(str(a)) and not win.offline_bar.isVisibleTo(win)
    assert not win.shortcut_state.get(str(a)).missing


def test_click_on_a_cached_shortcut_does_not_rescan(qtbot, tmp_path: Path, monkeypatch) -> None:
    a, b = _lib(tmp_path, "a"), _lib(tmp_path, "b")
    _cached_window(qtbot, tmp_path, [a, b])
    win = _window(qtbot, tmp_path, [a, b])
    qtbot.waitUntil(lambda: not win.is_busy and {str(a), str(b)} <= win.session.loaded_origins)
    qtbot.waitUntil(lambda: not win._index_running)
    qtbot.wait(50)
    win.shortcuts.select_path(str(a))  # the window opened on b (the last selection): move away from it
    win.session.remove_origin(str(b))  # as if it had not been loaded yet
    win.session.loaded_origins.discard(str(b))
    calls: list = []
    monkeypatch.setattr(win, "reindex_shortcuts", lambda *a_, **k: calls.append("reindex"))
    monkeypatch.setattr(win.worker, "verify", lambda *a_, **k: calls.append("verify"))
    win.shortcuts.select_path(str(b))
    qtbot.waitUntil(lambda: not win.is_busy and str(b) in win.session.loaded_origins)
    qtbot.wait(100)
    assert calls == []
