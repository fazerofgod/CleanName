"""Fast verify on a slow volume: concurrent bulk listing in the scanner, drops and Apply preempt a verify."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from cleanname.core import fastwalk
from cleanname.core.config import Settings
from cleanname.core.models import MediaItem, Mode
from cleanname.core.scanner import ScanResult, SkippedEntry, _Scanner, _sort_key, birthtime_ns, scan
from cleanname.core.session import Session
from cleanname.ui.main_window import MainWindow
import pytest

pytestmark = pytest.mark.usefixtures("tick_all")

DUNE = "Dune.2021.2160p.BluRay-GRP"
HEAT = "Heat.1995.1080p.BluRay-GRP"


class _OldScanner(_Scanner):
    """Reference: the sequential ``os.scandir`` + ``lstat`` walk the scanner had before the fast listing."""

    def _classify_entry(self, entry, path):  # type: ignore[override]
        try:
            if entry.is_symlink():
                return self._classify_link(path)
            if entry.is_dir(follow_symlinks=False):
                return True, True, (None, None, None), False
            st = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                return self._classify_link(path)
            return False, False, (st.st_size, st.st_mtime_ns, birthtime_ns(st)), False
        except FileNotFoundError:
            self._skip(path, "path does not exist")
        except OSError as exc:
            self._skip(path, f"cannot read: {exc.strerror or exc}")
        return None

    def _walk(self, folder, depth, add_folders, real_folder=None):  # type: ignore[override]
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: _sort_key(e.name))
        except OSError as exc:
            self._skip(folder, f"cannot list folder: {exc.strerror or exc}")
            return
        real_folder = real_folder or os.path.realpath(folder)
        self.result.listing[folder] = {
            e.name: ("l" if e.is_symlink() else "d" if e.is_dir(follow_symlinks=False) else "f") for e in entries}
        for entry in entries:
            self._check_cancel()
            path = folder / entry.name
            reason = self._filtered(path)
            if reason is not None:
                self._skip(path, reason)
                continue
            kind = self._classify_entry(entry, path)
            if kind is None:
                continue
            is_dir, traversable, stat_of, is_link = kind
            real = os.path.realpath(path) if is_link else os.path.join(real_folder, entry.name)
            if self.on_path is not None:
                self.on_path(path, is_dir)
            if is_dir:
                if add_folders:
                    self._add(path, True, real, stat_of)
                if traversable and depth < self.scan.max_depth:
                    self._walk(path, depth + 1, add_folders, real)
            else:
                self._add(path, False, real, stat_of)


def _tree(root: Path) -> Path:
    top = root / "lib"
    for i in range(5):
        folder = top / f"Show {i}" / "Season 1" / "extras"
        folder.mkdir(parents=True)
        (top / f"Show {i}" / f"Show.{i}.S01E01.mkv").write_bytes(b"x" * (i + 1))
        (top / f"Show {i}" / "Season 1" / f"Show.{i}.S01E02.mkv").write_bytes(b"yy")
        (folder / "deep.mkv").write_bytes(b"z")
    (top / ".hidden").write_bytes(b"h")
    (top / "movie.part").write_bytes(b"p")
    (top / "link.mkv").symlink_to(top / "Show 0" / "Show.0.S01E01.mkv")
    (top / "dirlink").symlink_to(top / "Show 1")
    (top / "broken.mkv").symlink_to(top / "nowhere.mkv")
    return top


def _key(result: ScanResult) -> tuple:
    return (
        [(i.source, i.is_dir, i.size, i.mtime) for i in result.items],
        sorted((s.path, s.reason) for s in result.skipped),
        result.duplicates, result.warnings, result.limit_exceeded, result.reals, result.listing)


def _same(top: Path, settings: Settings, behavior: str = "both") -> ScanResult:
    new = scan([top], settings, Mode.PLEX, folder_behavior=behavior)
    old = _OldScanner(settings, Mode.PLEX, None, None, None, False, behavior).run([top])
    assert _key(new) == _key(old)
    for a, b in zip(new.items, old.items, strict=True):  # the bulk call is exact; Python's float birthtime is not
        assert (a.added is None) == (b.added is None)
        assert a.added is None or abs(a.added - b.added) < 1000
    return new


def test_scan_result_is_identical_to_the_sequential_walk(tmp_path: Path) -> None:
    top = _tree(tmp_path)
    settings = Settings()
    settings.scan.follow_symlinks = True
    result = _same(top, settings)
    assert len(result.items) > 20 and any(isinstance(s, SkippedEntry) for s in result.skipped)
    assert top / "link.mkv" in result.reals  # a followed link to a file is an item


def test_identical_with_hidden_excluded_depth_and_unfollowed_links(tmp_path: Path) -> None:
    top = _tree(tmp_path)
    for follow in (False, True):
        for depth in (1, 2, 10):
            settings = Settings()
            settings.scan.follow_symlinks = follow
            settings.scan.include_hidden = depth == 2
            settings.scan.max_depth = depth
            settings.scan.exclude_patterns = ["*.part", "extras"]
            _same(top, settings, "contents")


def test_listing_overlaps_across_folders(tmp_path: Path, monkeypatch) -> None:
    top = tmp_path / "lib"
    for i in range(40):
        (top / f"F{i}").mkdir(parents=True)
        (top / f"F{i}" / "a.mkv").write_bytes(b"x")
    real = fastwalk.list_dir

    def slow(path, **kw):
        time.sleep(0.05)
        return real(path, **kw)

    monkeypatch.setattr(fastwalk, "list_dir", slow)
    t0 = time.perf_counter()
    result = scan([top], Settings(), Mode.PLEX, folder_behavior="contents")
    elapsed = time.perf_counter() - t0
    assert len(result.listing) == 41 and len([i for i in result.items if not i.is_dir]) == 40
    assert elapsed < 40 * 0.05 / 2, elapsed  # sequential would take 2.05 s


def test_cancel_stops_a_scan_blocked_on_a_slow_listing(tmp_path: Path, monkeypatch) -> None:
    import threading

    (tmp_path / "lib" / "a").mkdir(parents=True)
    monkeypatch.setattr(fastwalk, "list_dir", lambda *a, **k: time.sleep(5) or [])
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    t0 = time.perf_counter()
    scan([tmp_path / "lib"], Settings(), Mode.PLEX, cancel=cancel, folder_behavior="contents")
    assert time.perf_counter() - t0 < 1.0


def test_verify_maps_known_items_without_realpath(tmp_path: Path, monkeypatch) -> None:
    top = tmp_path / "lib"
    (top / DUNE).mkdir(parents=True)
    (top / DUNE / f"{DUNE}.mkv").write_bytes(b"x")
    session = Session(Settings(bookmarks=[str(top)]))
    session.verify()
    session.items.extend(
        MediaItem(source=tmp_path / "nas" / f"S{i}.mkv", is_dir=False, origin=str(tmp_path / "nas")) for i in range(50))
    calls: list[str] = []
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: calls.append(os.fspath(p)) or real(p, *a, **k))
    session.verify()
    assert not any("/nas/" in c for c in calls)


# -- window: a drop / Apply during a verification --------------------------------------------------

def _lib(root: Path) -> Path:
    folder = root / "lib" / DUNE
    folder.mkdir(parents=True)
    (folder / f"{DUNE}.mkv").write_bytes(b"x")
    return root / "lib"


def _drop_file(root: Path) -> Path:
    path = root / "dropped" / f"{HEAT}.mkv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def _window(qtbot, tmp_path: Path, lib: Path) -> MainWindow:
    win = MainWindow(Settings(bookmarks=[str(lib)]), state_path=tmp_path / "ui.json",
                     shortcut_state_file=tmp_path / "sc.json")
    qtbot.addWidget(win)
    return win


def _slow_listing(monkeypatch, delay: float = 0.4) -> None:
    real = fastwalk.list_dir
    monkeypatch.setattr(fastwalk, "list_dir", lambda p, **k: (time.sleep(delay), real(p, **k))[1])


def _idle(win: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not win.is_busy and not win._queued_drops and not win._requeue_verify, timeout=60000)
    qtbot.waitUntil(lambda: not win._plan_stale and not win.is_busy, timeout=60000)


def test_a_drop_cancels_a_user_verify_runs_at_once_and_the_verify_restarts(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, lib)
    _slow_listing(monkeypatch)
    order: list[str] = []
    win.worker.verify_finished.connect(lambda _r: order.append("verify"))
    win.worker.scan_finished.connect(lambda _r: order.append("drop"))
    win.verify()
    assert win.is_busy and win._verify_running()
    win.add_paths([_drop_file(tmp_path)])
    assert win._preempted and win._queued_drops
    qtbot.waitUntil(lambda: order.count("verify") >= 2 and "drop" in order, timeout=60000)
    _idle(win, qtbot)
    assert order[:2] == ["verify", "drop"]  # the cancelled verify ends, the drop goes before the restart
    assert order.count("verify") == 2 and order.index("drop") < len(order) - 1
    assert any(i.origin is None for i in win.session.items)
    assert str(lib) in win.session.loaded_origins and not win._requeue_verify


def test_apply_is_enabled_during_a_verify_and_cancels_it(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, lib)
    dropped = _drop_file(tmp_path)
    win.add_paths([dropped])
    _idle(win, qtbot)
    assert win.apply_button.isEnabled()
    _slow_listing(monkeypatch)
    verifies: list[int] = []
    win.worker.verify_finished.connect(lambda _r: verifies.append(1))
    win.verify()
    assert win.is_busy and win._verify_running()
    assert win.apply_button.isEnabled()  # pending renames: Apply stays available during the verification
    win.apply_button.click()
    assert win._apply_after_preempt and win._preempted
    qtbot.waitUntil(lambda: len(verifies) >= 2, timeout=60000)  # cancelled one, then the restarted one
    _idle(win, qtbot)
    assert not dropped.exists()  # Apply ran
    assert not win._apply_after_preempt and not win._requeue_verify
    assert str(lib) in win.session.loaded_origins


def test_apply_stays_disabled_during_a_verify_without_pending_renames(qtbot, tmp_path: Path, monkeypatch) -> None:
    lib = _lib(tmp_path)
    win = _window(qtbot, tmp_path, lib)
    _slow_listing(monkeypatch)
    win.verify()
    assert win.is_busy and not win.apply_button.isEnabled()
    win.worker.cancel()
    qtbot.waitUntil(lambda: not win.is_busy, timeout=60000)
