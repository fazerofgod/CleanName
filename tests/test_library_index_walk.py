"""The library index walks with core/fastwalk: same rows as a plain walk, listings made concurrently, quiet cancel."""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
import time
from pathlib import Path

from cleanname.core import fastwalk, volumes
from cleanname.core.library_index import LibraryIndex

STAGING = "CREATE TEMP TABLE staging(relpath TEXT PRIMARY KEY, is_dir INTEGER, size INTEGER, mtime_ns INTEGER, dev INTEGER, ino INTEGER)"


def _staging() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute(STAGING)
    return conn


def _rows(conn: sqlite3.Connection) -> dict[str, tuple]:
    return {row[0]: tuple(row[1:]) for row in conn.execute("SELECT * FROM temp.staging")}


def _expected(root: Path) -> dict[str, tuple]:
    """What a plain ``os.walk`` + ``lstat`` finds: no link, nothing hidden, folders weigh 0."""
    out: dict[str, tuple] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and not os.path.islink(os.path.join(dirpath, d))]
        rel_dir = os.path.relpath(dirpath, root)
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            if name.startswith(".") or os.path.islink(full):
                continue
            st = os.lstat(full)
            folder = stat.S_ISDIR(st.st_mode)
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            out[rel] = (int(folder), 0 if folder else st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)
    return out


def _tree(root: Path) -> None:
    (root / "Séries été" / "Saison 1").mkdir(parents=True)
    (root / "Séries été" / "Saison 1" / "épisode 1.mkv").write_bytes(b"x" * 4321)
    (root / "Séries été" / "Saison 1" / "épisode 1.fr.srt").write_text("sous-titres")
    (root / "film (2020).mkv").write_bytes(b"y" * 99)
    (root / "empty").mkdir()
    (root / ".hidden").write_text("h")
    (root / ".cleanname-quarantine").mkdir()
    (root / ".cleanname-quarantine" / "x.mkv").write_text("q")
    outside = root.parent / (root.name + "-outside")
    outside.mkdir()
    (outside / "big.bin").write_bytes(b"z" * 10)
    (root / "link_dir").symlink_to(outside)
    (root / "link_file.mkv").symlink_to(outside / "big.bin")
    (root / "broken").symlink_to("nowhere")
    os.link(root / "film (2020).mkv", root / "Séries été" / "hardlink.mkv")


def test_the_walk_gives_the_rows_of_a_plain_walk(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    root.mkdir()
    _tree(root)
    conn = _staging()
    count, errors, unreadable, root_failed = LibraryIndex._walk(root, conn, None, None)
    rows = _rows(conn)
    assert rows == _expected(root)
    assert (count, errors, unreadable, root_failed) == (len(rows), 0, [], False)
    assert "link_dir" not in rows and ".cleanname-quarantine/x.mkv" not in rows and "empty" in rows


def _slow_listings(monkeypatch, delay: float) -> None:
    real = fastwalk.list_dir

    def slow(path, **kwargs):
        time.sleep(delay)  # the round trip of a NAS
        return real(path, **kwargs)

    monkeypatch.setattr(fastwalk, "list_dir", slow)


def _wide(root: Path, folders: int) -> None:
    for i in range(folders):
        (root / f"show {i:02d}").mkdir(parents=True)
        (root / f"show {i:02d}" / "e.mkv").write_bytes(b"v")


def test_folders_of_a_network_volume_are_listed_concurrently(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "lib"
    _wide(root, 30)
    _slow_listings(monkeypatch, 0.05)
    monkeypatch.setattr(volumes, "volume_root", lambda path: Path("/Volumes/Fake"))  # as if under /Volumes
    conn = _staging()
    start = time.monotonic()
    count, errors, _unreadable, _failed = LibraryIndex._walk(root, conn, None, None)
    elapsed = time.monotonic() - start
    assert (count, errors) == (60, 0)
    assert elapsed < 31 * 0.05 / 2.5, f"{elapsed:.2f} s: the folders were listed one after the other"


def test_cancel_stops_the_walk_and_its_threads(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "lib"
    _wide(root, 30)
    _slow_listings(monkeypatch, 0.05)
    monkeypatch.setattr(volumes, "volume_root", lambda path: Path("/Volumes/Fake"))
    cancel = threading.Event()
    start = time.monotonic()
    walked = LibraryIndex._walk(root, _staging(), cancel, lambda n, p: cancel.set())
    assert walked is None and time.monotonic() - start < 1.0
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and any(t.name.startswith("cleanname-walk") for t in threading.enumerate()):
        time.sleep(0.05)
    assert not any(t.name.startswith("cleanname-walk") for t in threading.enumerate())


def test_a_cancel_set_before_the_walk_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    _wide(root, 3)
    cancel = threading.Event()
    cancel.set()
    conn = _staging()
    assert LibraryIndex._walk(root, conn, cancel, None) is None
    assert _rows(conn) == {}
