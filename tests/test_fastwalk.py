"""fastwalk: attributes with the listing (bulk or plain), listings made ahead on daemon threads."""

from __future__ import annotations

import os
import stat
import threading
import time
import unicodedata
from pathlib import Path

import pytest

from cleanname.core import fastwalk
from cleanname.core.fastwalk import DirLister, Entry, list_dir, walk

BULK = [False, True] if fastwalk.bulk_available() else [False]


def _tree(root: Path) -> None:
    (root / "Séries été").mkdir()
    (root / "Séries été" / "épisode 1.mkv").write_bytes(b"x" * 1234)
    (root / unicodedata.normalize("NFD", "Café noir.txt")).write_text("décomposé")
    (root / "empty.bin").write_bytes(b"")
    big = root / "sparse.bin"
    with open(big, "wb") as handle:
        handle.truncate(5 * 2**30)  # > 4 GiB: the size must not be truncated to 32 bits
    (root / ".hidden").write_text("h")
    (root / "dir").mkdir()
    os.utime(root / "empty.bin", ns=(1_600_000_000_123_456_789, 1_600_000_000_123_456_789))
    (root / "link").symlink_to("empty.bin")
    (root / "dirlink").symlink_to("dir")
    (root / "broken").symlink_to("nowhere")


def _expected(path: str) -> Entry:
    st = os.lstat(path)
    link, folder = stat.S_ISLNK(st.st_mode), stat.S_ISDIR(st.st_mode)
    return Entry(os.path.basename(path), path, folder, link, None if folder else st.st_size, st.st_mtime_ns,
                 fastwalk.added_ns(path) or fastwalk._birthtime_ns(st), st.st_dev, st.st_ino)


def _same(got: Entry, want: Entry) -> None:
    assert (got.name, got.path, got.is_dir, got.is_symlink, got.size, got.mtime_ns, got.dev, got.ino) == (
        want.name, want.path, want.is_dir, want.is_symlink, want.size, want.mtime_ns, want.dev, want.ino)
    if want.birthtime_ns is not None:
        assert got.birthtime_ns is not None and abs(got.birthtime_ns - want.birthtime_ns) < 1_000  # float rounding


@pytest.mark.parametrize("bulk", BULK)
def test_list_dir_matches_lstat(tmp_path: Path, bulk: bool) -> None:
    _tree(tmp_path)
    entries = {e.name: e for e in list_dir(tmp_path, bulk=bulk)}
    assert set(entries) == set(os.listdir(tmp_path))  # same names, byte for byte (NFD kept), no . and ..
    for name, entry in entries.items():
        _same(entry, _expected(os.path.join(tmp_path, name)))
    assert entries["sparse.bin"].size == 5 * 2**30
    assert entries["empty.bin"].mtime_ns == 1_600_000_000_123_456_789
    assert entries["link"].is_symlink and not entries["link"].is_dir
    assert entries["dirlink"].is_symlink and not entries["dirlink"].is_dir  # a link to a folder is a link
    assert entries["broken"].is_symlink and entries["dir"].is_dir and entries["dir"].size is None


@pytest.mark.parametrize("bulk", BULK)
def test_a_big_directory_needs_several_buffers(tmp_path: Path, bulk: bool) -> None:
    for i in range(6000):
        (tmp_path / f"file {i:05d} é.mkv").write_bytes(b"z" * (i % 7))
    entries = list_dir(tmp_path, bulk=bulk)
    assert len(entries) == 6000 and len({e.name for e in entries}) == 6000
    sample = {e.name: e for e in entries}
    for i in (0, 1, 2999, 5999):
        name = f"file {i:05d} é.mkv"
        _same(sample[name], _expected(os.path.join(tmp_path, name)))


@pytest.mark.parametrize("bulk", BULK)
def test_errors_are_oserrors_like_scandir(tmp_path: Path, bulk: bool) -> None:
    with pytest.raises(FileNotFoundError):
        list_dir(tmp_path / "missing", bulk=bulk)
    plain = tmp_path / "plain.txt"
    plain.write_text("x")
    with pytest.raises(NotADirectoryError):
        list_dir(plain, bulk=bulk)
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        with pytest.raises(PermissionError):
            list_dir(locked, bulk=bulk)
    finally:
        locked.chmod(0o755)


def test_plain_listing_can_spare_the_stat_of_folders(tmp_path: Path) -> None:
    (tmp_path / "d").mkdir()
    (tmp_path / "f").write_bytes(b"ab")
    got = {e.name: e for e in list_dir(tmp_path, bulk=False, stat_dirs=False)}
    assert got["d"].is_dir and got["d"].mtime_ns is None and got["f"].size == 2


# -- concurrency (a fake lister stands for the latency of a NAS) ----------------------------------------------
def _slow(delay: float, calls: list[str] | None = None):
    def lister(path: str) -> list[Entry]:
        time.sleep(delay)
        if calls is not None:
            calls.append(path)
        return []

    return lister


def test_prefetch_overlaps_the_latency() -> None:
    folders = [f"/fake/{i}" for i in range(24)]
    start = time.monotonic()
    with DirLister(8, window=64, lister=_slow(0.05)) as lister:
        for folder in folders:
            lister.prefetch(folder)
        for folder in folders:
            lister.get(folder)
    elapsed = time.monotonic() - start
    assert elapsed < 24 * 0.05 / 3, f"{elapsed:.2f} s: the listings did not overlap"


def test_get_lists_in_place_when_nothing_was_asked() -> None:
    calls: list[str] = []
    with DirLister(2, lister=_slow(0, calls)) as lister:
        assert lister.get("/x") == [] and calls == ["/x"]


def test_the_window_bounds_what_is_kept_ahead() -> None:
    calls: list[str] = []
    with DirLister(2, window=3, lister=_slow(0, calls)) as lister:
        for i in range(10):
            lister.prefetch(f"/p/{i}")
        time.sleep(0.2)
        assert len(calls) == 3  # the others were not asked
        lister.forget("/p/0")
        lister.prefetch("/p/9")  # a slot is free again


def test_an_error_comes_out_of_get(tmp_path: Path) -> None:
    with DirLister(2) as lister:
        lister.prefetch(tmp_path / "missing")
        with pytest.raises(FileNotFoundError):
            lister.get(tmp_path / "missing")


def _wide_tree(root: Path) -> set[str]:
    folders = {str(root)}
    for a in range(5):
        for b in range(4):
            leaf = root / f"a{a}" / f"b{b}"
            leaf.mkdir(parents=True)
            (leaf / "f.txt").write_text("x")
            folders.update({str(leaf.parent), str(leaf)})
    return folders


@pytest.mark.parametrize("bulk", BULK)
def test_walk_visits_every_folder_once(tmp_path: Path, bulk: bool) -> None:
    folders = _wide_tree(tmp_path)
    seen: dict[str, list[Entry]] = {}
    for folder, entries in walk(tmp_path, workers=4, bulk=bulk):
        assert not isinstance(entries, OSError) and folder not in seen
        seen[folder] = entries
    assert set(seen) == folders
    assert {e.name for e in seen[str(tmp_path / "a0" / "b0")]} == {"f.txt"}


def test_walk_reports_an_unreadable_folder_and_goes_on(tmp_path: Path) -> None:
    _wide_tree(tmp_path)
    locked = tmp_path / "a0" / "b0"
    locked.chmod(0)
    try:
        results = dict(walk(tmp_path, workers=4))
    finally:
        locked.chmod(0o755)
    assert isinstance(results[str(locked)], PermissionError)
    assert not isinstance(results[str(tmp_path / "a1" / "b1")], OSError)


def test_walk_descend_filters_folders(tmp_path: Path) -> None:
    _wide_tree(tmp_path)
    folders = {f for f, _ in walk(tmp_path, workers=2, descend=lambda e: e.name != "a2")}
    assert str(tmp_path / "a1") in folders and str(tmp_path / "a2" / "b0") not in folders


def test_walk_cancel_ends_quickly_and_stops_listing(tmp_path: Path) -> None:
    calls: list[str] = []

    def lister(path: str) -> list[Entry]:
        time.sleep(0.2)
        calls.append(path)
        return [Entry(f"d{i}", f"{path}/d{i}", True, False, None, 0, None, 0, 0) for i in range(6)]

    cancel = threading.Event()
    start = time.monotonic()
    count = 0
    for _folder, _entries in walk("/fake", workers=4, cancel=cancel, lister=lister):
        count += 1
        if count == 3:
            cancel.set()
    assert time.monotonic() - start < 1.5
    done = len(calls)
    time.sleep(0.6)
    assert len(calls) <= done + 4  # at most what was already running


def test_walk_workers_are_daemons_and_leave_after_close() -> None:
    gate = threading.Event()

    def stuck(path: str) -> list[Entry]:
        gate.wait(5)  # a mount that never answers
        return []

    lister = DirLister(3, lister=stuck)
    for i in range(3):
        lister.prefetch(f"/hung/{i}")
    time.sleep(0.1)
    workers = [t for t in threading.enumerate() if t.name.startswith("cleanname-walk")]
    assert workers and all(t.daemon for t in workers)  # none of them can hang the interpreter's exit
    start = time.monotonic()
    lister.close()
    assert time.monotonic() - start < 0.5  # close does not wait for a stuck call
    gate.set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and any(t.is_alive() for t in workers):
        time.sleep(0.05)
    assert not any(t.is_alive() for t in workers)


@pytest.mark.skipif(not fastwalk.bulk_available(), reason="macOS only")
def test_added_time_follows_a_move(tmp_path: Path) -> None:
    """Finder's "Date Added" changes when a file is moved to another folder; the bulk listing agrees."""
    import time
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    src = tmp_path / "a" / "f.bin"
    src.write_bytes(b"x")
    before = fastwalk.added_ns(str(src))
    assert before is not None
    time.sleep(0.05)
    dst = tmp_path / "b" / "f.bin"
    os.rename(src, dst)
    after = fastwalk.added_ns(str(dst))
    assert after is not None and after > before
    assert after >= fastwalk._birthtime_ns(os.lstat(dst))
    (entry,) = list_dir(tmp_path / "b", bulk=True)
    assert entry.birthtime_ns == after
