from __future__ import annotations

import os
import threading
from pathlib import Path

from cleanname.core.config import Settings
from cleanname.core.models import Mode
from cleanname.core.scanner import find_content_duplicates, scan
from helpers import make_tree, snapshot_tree


def _names(result, root: Path) -> list[str]:
    return [str(i.source.relative_to(root)) for i in result.items]


def _settings(behavior: str = "contents", **scan_kw) -> Settings:
    s = Settings()
    s.scan.folder_drop_behavior = {"clean": behavior, "rename": behavior, "organize": behavior}
    for k, v in scan_kw.items():
        setattr(s.scan, k, v)
    return s


def test_depth_limits_recursion(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/a.mkv", "d/s/b.mkv", "d/s/t/c.mkv"])
    r1 = scan([tmp_path / "d"], _settings(max_depth=1), Mode.CLEAN)
    assert _names(r1, tmp_path) == ["d/a.mkv", "d/s"]
    r2 = scan([tmp_path / "d"], _settings(max_depth=2), Mode.CLEAN)
    assert "d/s/b.mkv" in _names(r2, tmp_path) and "d/s/t/c.mkv" not in _names(r2, tmp_path)


def test_deterministic_case_insensitive_order(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/b.mkv", "d/A.mkv", "d/C.mkv"])
    r = scan([tmp_path / "d"], _settings(), Mode.CLEAN)
    assert [i.source.name for i in r.items] == ["A.mkv", "b.mkv", "C.mkv"]


def test_exclusions_and_partial_files(tmp_path: Path) -> None:
    names = ["a.mkv", "x.part", "x.!qB", "x.crdownload", ".cleanname-partial-1", "Thumbs.tmp", ".DS_Store"]
    make_tree(tmp_path, [f"d/{n}" for n in names])
    r = scan([tmp_path / "d"], _settings(include_hidden=True), Mode.CLEAN)
    assert _names(r, tmp_path) == ["d/a.mkv"]
    assert len(r.skipped) == len(names) - 1
    assert all("pattern" in s.reason for s in r.skipped)


def test_hidden_files(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/.hidden.mkv", "d/.dir/x.mkv", "d/a.mkv"])
    assert _names(scan([tmp_path / "d"], _settings(), Mode.CLEAN), tmp_path) == ["d/a.mkv"]
    shown = scan([tmp_path / "d"], _settings(include_hidden=True), Mode.CLEAN)
    assert "d/.hidden.mkv" in _names(shown, tmp_path) and "d/.dir/x.mkv" in _names(shown, tmp_path)


def test_missing_path_is_skipped(tmp_path: Path) -> None:
    r = scan([tmp_path / "nope"], _settings(), Mode.CLEAN)
    assert not r.items and r.skipped[0].reason == "path does not exist"


def test_symlink_skipped_and_dirs_never_traversed(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/real.mkv", "other/inner.mkv"])
    os.symlink(tmp_path / "d/real.mkv", tmp_path / "d/link.mkv")
    os.symlink(tmp_path / "other", tmp_path / "d/linkdir")
    r = scan([tmp_path / "d"], _settings(), Mode.CLEAN)
    assert _names(r, tmp_path) == ["d/real.mkv"]
    assert {s.reason for s in r.skipped} == {"symbolic link (not followed)"}
    r = scan([tmp_path / "d"], _settings(follow_symlinks=True), Mode.CLEAN)
    assert r.duplicates == [tmp_path / "d/real.mkv"]  # link sorts first, same realpath
    assert not any("inner.mkv" in str(i.source) for i in r.items)


def test_limit_exceeded(tmp_path: Path) -> None:
    make_tree(tmp_path, [f"d/{n}.mkv" for n in "abcde"])
    r = scan([tmp_path / "d"], _settings(max_items=3), Mode.CLEAN)
    assert r.limit_exceeded and len(r.items) == 3
    r = scan([tmp_path / "d"], _settings(max_items=3), Mode.CLEAN, allow_exceed_limit=True)
    assert not r.limit_exceeded and len(r.items) == 5


def test_folder_drop_behaviors(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/a.mkv"])
    assert _names(scan([tmp_path / "d"], _settings("itself"), Mode.CLEAN), tmp_path) == ["d"]
    assert _names(scan([tmp_path / "d"], _settings("contents"), Mode.CLEAN), tmp_path) == ["d/a.mkv"]
    both = scan([tmp_path / "d"], _settings("both"), Mode.CLEAN)
    assert _names(both, tmp_path) == ["d", "d/a.mkv"] and both.items[0].is_dir


def test_behavior_is_per_mode(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/a.mkv"])
    s = Settings()  # defaults: clean=both, organize=contents
    assert len(scan([tmp_path / "d"], s, Mode.CLEAN).items) == 2
    assert len(scan([tmp_path / "d"], s, Mode.ORGANIZE).items) == 1


def test_duplicates_by_path(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/a.mkv", "d/b.mkv"])
    r = scan([tmp_path / "d/a.mkv", tmp_path / "d/a.mkv", tmp_path / "d"], _settings(), Mode.CLEAN)
    assert _names(r, tmp_path) == ["d/a.mkv", "d/b.mkv"]
    assert r.duplicates == [tmp_path / "d/a.mkv", tmp_path / "d/a.mkv"]
    r = scan([tmp_path / "d"], _settings(), Mode.CLEAN, existing={tmp_path / "d/b.mkv"})
    assert _names(r, tmp_path) == ["d/a.mkv"] and r.duplicates == [tmp_path / "d/b.mkv"]


def test_library_root_warning(tmp_path: Path) -> None:
    make_tree(tmp_path, ["lib/Movies/x/a.mkv", "other/b.mkv"])
    s = _settings()
    s.roots.movies = str(tmp_path / "lib/Movies")
    assert scan([tmp_path / "lib/Movies"], s, Mode.ORGANIZE).warnings
    assert scan([tmp_path / "lib"], s, Mode.ORGANIZE).warnings
    assert not scan([tmp_path / "other"], s, Mode.ORGANIZE).warnings


def test_cancel_and_progress(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/a.mkv", "d/b.mkv"])
    seen: list[int] = []
    scan([tmp_path / "d"], _settings(), Mode.CLEAN, progress=seen.append)
    assert seen == [1, 2]
    ev = threading.Event()
    ev.set()
    assert scan([tmp_path / "d"], _settings(), Mode.CLEAN, cancel=ev).items == []


def test_content_duplicates(tmp_path: Path) -> None:
    make_tree(tmp_path, ["d/"])
    (tmp_path / "d/a.mkv").write_bytes(b"same-content")
    (tmp_path / "d/b.mkv").write_bytes(b"same-content")
    (tmp_path / "d/c.mkv").write_bytes(b"diff-content!")
    (tmp_path / "d/e.mkv").write_bytes(b"other-bytes")  # same size as a/b, different hash? no: 11 vs 12
    (tmp_path / "d/f.mkv").write_bytes(b"same-conten2")  # same size as a/b, different hash
    (tmp_path / "d/z1.mkv").write_bytes(b"")
    (tmp_path / "d/z2.mkv").write_bytes(b"")
    before = snapshot_tree(tmp_path)
    items = scan([tmp_path / "d"], _settings(), Mode.CLEAN).items
    groups = find_content_duplicates(items)
    assert [sorted(i.source.name for i in g) for g in groups] == [["a.mkv", "b.mkv"]]
    assert snapshot_tree(tmp_path) == before
