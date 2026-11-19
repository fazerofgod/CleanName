"""Library index: snapshots, diffs, remaps, sizes (core, no Qt)."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from cleanname.core.config import Settings, app_support_dir
from cleanname.core.history import HistoryStore
from cleanname.core.library_index import LibraryIndex
from cleanname.core.session import Session
from helpers import build_plex_tree, make_tree


@pytest.fixture
def idx(tmp_path: Path) -> LibraryIndex:
    index = LibraryIndex(tmp_path / "state" / "index.sqlite")
    yield index
    index.close()


@pytest.fixture
def shortcut(tmp_path: Path) -> Path:
    root = tmp_path / "lib"
    make_tree(root, ["a/one.mkv", "a/sub/two.mkv", "b/three.mkv", "empty/", "top.txt"])
    return root


def write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_default_path_is_isolated_by_cleanname_home() -> None:
    assert LibraryIndex().path == app_support_dir() / "library_index.sqlite"
    assert "cleanname_home" in str(LibraryIndex().path)


def test_baseline_then_new_then_removed(idx: LibraryIndex, shortcut: Path) -> None:
    first = idx.index_shortcut(shortcut)
    assert first.complete and first.diff.baseline and first.diff.empty
    assert first.entries == 8  # 4 files + folders a, a/sub, b, empty
    again = idx.index_shortcut(shortcut)
    assert not again.diff.baseline and again.diff.empty

    make_tree(shortcut, ["new_dir/inside.mkv", "a/added.mkv"])
    third = idx.index_shortcut(shortcut)
    assert third.diff.new_dirs == ["new_dir"]
    assert sorted(third.diff.new_files) == ["a/added.mkv", "new_dir/inside.mkv"]
    assert idx.last_diff(shortcut) is third.diff
    assert idx.index_shortcut(shortcut).diff.empty  # seen once, no longer new

    (shortcut / "top.txt").unlink()
    fourth = idx.index_shortcut(shortcut)
    assert fourth.diff.removed == ["top.txt"] and not fourth.diff.new_files
    summary = idx.summary(shortcut)
    assert summary.complete and summary.entries == fourth.entries and summary.errors == 0


def test_hidden_cleanname_and_symlinks_are_ignored(idx: LibraryIndex, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    make_tree(root, ["real.mkv", ".hidden", ".cleanname-quarantine/x.mkv", ".git/config"])
    outside = tmp_path / "outside"
    write(outside / "big.bin", 5000)
    (root / "link_dir").symlink_to(outside)
    (root / "link_file.mkv").symlink_to(outside / "big.bin")
    result = idx.index_shortcut(root)
    assert idx.relpaths(root) == {"real.mkv"} and result.total_size == 0


def test_hard_links_counted_once_in_total(idx: LibraryIndex, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write(root / "a.bin", 1000)
    os.link(root / "a.bin", root / "b.bin")
    write(root / "c.bin", 10)
    result = idx.index_shortcut(root)
    assert result.entries == 3 and result.total_size == 1010
    assert idx.summary(root).total_size == 1010


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
def test_unreadable_folder_is_an_error_not_a_crash(idx: LibraryIndex, shortcut: Path) -> None:
    idx.index_shortcut(shortcut)
    locked = shortcut / "a"
    locked.chmod(0)
    try:
        result = idx.index_shortcut(shortcut)
    finally:
        locked.chmod(0o755)
    assert result.complete and result.errors >= 1
    assert result.diff.empty  # what is below the unreadable folder is kept, not "removed"
    assert idx.summary(shortcut).errors >= 1


def test_missing_root_keeps_previous_index(idx: LibraryIndex, shortcut: Path, tmp_path: Path) -> None:
    idx.index_shortcut(shortcut)
    before = idx.relpaths(shortcut)
    moved = tmp_path / "gone"
    shortcut.rename(moved)
    result = idx.index_shortcut(shortcut)
    assert result.missing and result.diff is None
    assert idx.relpaths(shortcut) == before and idx.summary(shortcut) is not None


def test_cancelled_walk_changes_nothing(idx: LibraryIndex, shortcut: Path) -> None:
    idx.index_shortcut(shortcut)
    before = idx.relpaths(shortcut)
    make_tree(shortcut, ["more/x.mkv"])
    cancel = threading.Event()
    result = idx.index_shortcut(shortcut, cancel=cancel, progress=lambda n, p: cancel.set())
    assert result.cancelled and idx.relpaths(shortcut) == before
    assert idx.index_shortcut(shortcut).diff.new_files == ["more/x.mkv"]  # still new afterwards


def test_remap_rename_of_file_and_folder(idx: LibraryIndex, shortcut: Path) -> None:
    idx.index_shortcut(shortcut)
    (shortcut / "a/one.mkv").rename(shortcut / "a/One (2020).mkv")
    idx.remap(shortcut / "a/one.mkv", shortcut / "a/One (2020).mkv")
    (shortcut / "a").rename(shortcut / "A Folder")
    idx.remap(shortcut / "a", shortcut / "A Folder")
    result = idx.index_shortcut(shortcut)
    assert result.diff.empty
    assert "A Folder/sub/two.mkv" in idx.relpaths(shortcut)


def test_remap_into_new_folder_and_out_of_shortcut(idx: LibraryIndex, shortcut: Path, tmp_path: Path) -> None:
    idx.index_shortcut(shortcut)
    (shortcut / "new/deep").mkdir(parents=True)
    (shortcut / "b/three.mkv").rename(shortcut / "new/deep/three.mkv")
    idx.remap(shortcut / "b/three.mkv", shortcut / "new/deep/three.mkv")
    out = tmp_path / "elsewhere"
    out.mkdir()
    (shortcut / "top.txt").rename(out / "top.txt")
    idx.remap(shortcut / "top.txt", out / "top.txt")
    diff = idx.index_shortcut(shortcut).diff
    assert diff.empty


def test_remap_shortcut_and_forget(idx: LibraryIndex, shortcut: Path, tmp_path: Path) -> None:
    idx.index_shortcut(shortcut)
    renamed = tmp_path / "lib2"
    shortcut.rename(renamed)
    idx.remap_shortcut(shortcut, renamed)
    assert idx.summary(shortcut) is None and idx.summary(renamed) is not None
    assert idx.index_shortcut(renamed).diff.empty
    idx.forget(renamed)
    assert idx.summary(renamed) is None and idx.entry_count(renamed) == 0
    assert idx.index_shortcut(renamed).diff.baseline  # forgotten: back to a silent baseline


def test_remap_follows_a_moved_shortcut_folder(idx: LibraryIndex, shortcut: Path, tmp_path: Path) -> None:
    idx.index_shortcut(shortcut)
    parent = tmp_path / "container"
    parent.mkdir()
    shortcut.rename(parent / "lib")
    idx.remap(shortcut, parent / "lib")
    assert idx.index_shortcut(parent / "lib").diff.empty


def test_tree_sizes_aggregates_and_orders(idx: LibraryIndex, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write(root / "small/a.bin", 10)
    write(root / "big/x/y/z.bin", 500)
    write(root / "big/w.bin", 100)
    write(root / "mid.bin", 200)
    (root / "empty").mkdir()
    idx.index_shortcut(root)
    top = idx.tree_sizes(root)
    assert top.size == 810 and top.is_dir
    assert [c.name for c in top.children] == ["big", "mid.bin", "small", "empty"]
    assert [c.size for c in top.children] == [600, 200, 10, 0]
    big = top.children[0]
    assert [c.name for c in big.children] == ["x", "w.bin"] and big.children[0].is_dir
    shallow = idx.tree_sizes(root, depth=1)
    assert shallow.children[0].size == 600 and shallow.children[0].children == []
    sub = idx.tree_sizes(root, "big/x")
    assert sub.size == 500 and sub.relpath == "big/x" and sub.children[0].relpath == "big/x/y"
    assert idx.tree_sizes(root, "mid.bin").is_dir is False


def test_fifty_thousand_entries(idx: LibraryIndex, tmp_path: Path) -> None:
    root = tmp_path / "big"
    for d in range(50):
        folder = root / f"d{d:02d}"
        folder.mkdir(parents=True)
        for f in range(1000):
            (folder / f"f{f:04d}.bin").touch()
    started = time.monotonic()
    first = idx.index_shortcut(root)
    (root / "d00" / "f0000.bin").unlink()
    (root / "d49" / "added.bin").touch()
    second = idx.index_shortcut(root)
    elapsed = time.monotonic() - started
    assert first.entries == 50_050 and second.diff.new_files == ["d49/added.bin"]
    assert second.diff.removed == ["d00/f0000.bin"]
    assert elapsed < 60, f"indexing 50k entries twice took {elapsed:.1f}s"


def test_verify_does_not_truncate_large_shortcut(tmp_path: Path) -> None:
    root = tmp_path / "dl"
    for i in range(2100):  # more than the default scan.max_items (2000)
        write(root / "Extras" / f"note {i:04d}.txt", 1)
    session = Session(Settings(), settings_file=tmp_path / "s.json", library_index=LibraryIndex(tmp_path / "i.sqlite"))
    session.set_bookmarks([root])
    result = session.verify()
    assert result.files_scanned >= 2100 and not result.truncated
    assert not any("truncated" in w for w in result.warnings)


def test_session_apply_and_undo_keep_index_in_step(tmp_path: Path) -> None:
    dl = build_plex_tree(tmp_path / "root")
    index = LibraryIndex(tmp_path / "i.sqlite")
    session = Session(Settings(), settings_file=tmp_path / "s.json", library_index=index)
    session.set_bookmarks([dl])
    assert index.index_shortcut(dl).diff.baseline
    assert session.verify().added
    history = HistoryStore()
    report = session.apply(history)
    assert report.summary()["done"] > 0
    after = index.index_shortcut(dl).diff
    assert not after.new_dirs and not after.new_files, (after.new_dirs, after.new_files)
    assert set(after.removed) <= {str(p.relative_to(dl)) for p in report.removed_dirs}  # emptied folders only
    session.undo_last(history)
    undone = index.index_shortcut(dl).diff
    assert not undone.new_files, undone.new_files
    index.close()


def test_session_remove_bookmark_forgets_and_renamed_bookmark_follows(tmp_path: Path) -> None:
    index = LibraryIndex(tmp_path / "i.sqlite")
    root = tmp_path / "lib"
    make_tree(root, ["x.mkv"])
    session = Session(Settings(), settings_file=tmp_path / "s.json", library_index=index)
    session.set_bookmarks([root])
    index.index_shortcut(root)
    session.remove_bookmark(root)
    assert index.summary(root) is None
    index.close()
