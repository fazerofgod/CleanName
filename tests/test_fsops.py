"""Tests of the low-level safe filesystem primitives."""

from __future__ import annotations

import errno
import os
import shutil
import sys
import threading
from collections import namedtuple
from pathlib import Path

import pytest

from cleanname.core import fsops


def _write(path: Path, data: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _case_insensitive(tmp_path: Path) -> bool:
    probe = _write(tmp_path / "CaseProbe.txt")
    return (tmp_path / "caseprobe.txt").exists() and probe.exists()


def test_rename_simple(tmp_path: Path) -> None:
    src = _write(tmp_path / "a.txt", b"A")
    fsops.rename_no_replace(src, tmp_path / "b.txt")
    assert not src.exists() and (tmp_path / "b.txt").read_bytes() == b"A"


def test_rename_existing_target_is_never_replaced(tmp_path: Path) -> None:
    src = _write(tmp_path / "a.txt", b"A")
    dst = _write(tmp_path / "b.txt", b"B")
    with pytest.raises(FileExistsError):
        fsops.rename_no_replace(src, dst)
    assert src.read_bytes() == b"A" and dst.read_bytes() == b"B"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="renameat2 is Linux only")
def test_linux_atomic_rename_never_replaces(tmp_path: Path) -> None:
    src = _write(tmp_path / "a.txt", b"A")
    dst = _write(tmp_path / "b.txt", b"B")
    with pytest.raises(OSError) as info:
        fsops._renamex(os.fsencode(src), os.fsencode(dst), fsops.RENAME_EXCL)
    assert info.value.errno == errno.EEXIST
    assert src.read_bytes() == b"A" and dst.read_bytes() == b"B"
    fsops._renamex(os.fsencode(src), os.fsencode(tmp_path / "c.txt"), fsops.RENAME_EXCL)
    assert not src.exists() and (tmp_path / "c.txt").read_bytes() == b"A"


def test_rename_fallback_when_renamex_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_a: object) -> None:
        raise AttributeError("renamex_np")

    monkeypatch.setattr(fsops, "_renamex", missing)
    src = _write(tmp_path / "a.txt", b"A")
    fsops.rename_no_replace(src, tmp_path / "b.txt")
    assert (tmp_path / "b.txt").read_bytes() == b"A"
    other = _write(tmp_path / "c.txt", b"C")
    with pytest.raises(FileExistsError):
        fsops.rename_no_replace(other, tmp_path / "b.txt")
    assert other.read_bytes() == b"C" and (tmp_path / "b.txt").read_bytes() == b"A"


def test_rename_fallback_on_enotsup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def unsupported(*_a: object) -> None:
        raise OSError(errno.ENOTSUP, "not supported")

    monkeypatch.setattr(fsops, "_renamex", unsupported)
    src = _write(tmp_path / "a.txt", b"A")
    fsops.rename_no_replace(src, tmp_path / "b.txt")
    assert (tmp_path / "b.txt").read_bytes() == b"A"
    other = _write(tmp_path / "c.txt")
    with pytest.raises(FileExistsError):
        fsops.rename_no_replace(other, tmp_path / "b.txt")


def test_rename_exdev_raises_cross_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def exdev(*_a: object) -> None:
        raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(fsops, "_renamex", exdev)
    src = _write(tmp_path / "a.txt")
    with pytest.raises(fsops.CrossDeviceError):
        fsops.rename_no_replace(src, tmp_path / "b.txt")
    assert src.exists()


def test_rename_other_errors_keep_errno(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*_a: object) -> None:
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr(fsops, "_renamex", denied)
    src = _write(tmp_path / "a.txt")
    with pytest.raises(OSError) as info:
        fsops.rename_no_replace(src, tmp_path / "b.txt")
    assert info.value.errno == errno.EACCES
    assert info.value.filename == str(src) and info.value.filename2 == str(tmp_path / "b.txt")


def test_rename_case_only(tmp_path: Path) -> None:
    if not _case_insensitive(tmp_path):
        pytest.skip("case-sensitive filesystem")
    src = _write(tmp_path / "movie.mkv", b"M")
    fsops.rename_no_replace(src, tmp_path / "Movie.mkv")
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".mkv"] == ["Movie.mkv"]
    assert (tmp_path / "Movie.mkv").read_bytes() == b"M"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(fsops.TMP_PREFIX)]


def test_case_only_rename_of_an_nfd_name(tmp_path: Path) -> None:
    if not _case_insensitive(tmp_path):
        pytest.skip("case-sensitive filesystem")
    src = _write(tmp_path / "e\u0301cole.mkv", b"E")  # NFD, as often read from SMB
    dst = tmp_path / "\u00c9cole.mkv"  # NFC with an upper-case first letter
    assert fsops.is_case_only(src, dst)
    fsops.rename_no_replace(src, dst)
    assert dst.read_bytes() == b"E"


def test_copy_verify_move_refuses_a_source_changed_during_copy(tmp_path: Path) -> None:
    src = _write(tmp_path / "a" / "movie.mkv", b"x" * 10)
    dst = tmp_path / "b" / "movie.mkv"
    dst.parent.mkdir()

    def touch(copied: int, size: int) -> None:
        if copied == size:  # the source is still being written by someone else
            os.utime(src, ns=(1, 10**18))

    with pytest.raises(OSError, match="source changed"):
        fsops.copy_verify_move(src, dst, progress=touch)
    assert src.read_bytes() == b"x" * 10
    assert list(dst.parent.iterdir()) == []


def test_copy_verify_move_leaves_no_duplicate_when_source_cannot_be_removed(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _write(tmp_path / "a" / "movie.mkv", b"M")
    dst = tmp_path / "b" / "movie.mkv"
    dst.parent.mkdir()
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self == src:
            raise PermissionError(errno.EACCES, "read-only share", str(self))
        real_unlink(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(PermissionError):
        fsops.copy_verify_move(src, dst)
    assert src.read_bytes() == b"M"
    assert list(dst.parent.iterdir()) == []

def test_copy_verify_move_success_preserves_content_and_mtime(tmp_path: Path) -> None:
    src = _write(tmp_path / "src.bin", os.urandom(50_000))
    os.utime(src, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    expected = src.read_bytes()
    dst = tmp_path / "out" / "dst.bin"
    dst.parent.mkdir()
    seen: list[int] = []
    fsops.copy_verify_move(src, dst, chunk_size=4096, progress=lambda done, _t: seen.append(done))
    assert not src.exists() and dst.read_bytes() == expected
    assert dst.stat().st_mtime_ns == 1_600_000_000_000_000_000
    assert seen and seen[-1] == len(expected)
    assert os.listdir(dst.parent) == ["dst.bin"]


def test_copy_verify_move_size_mode(tmp_path: Path) -> None:
    src = _write(tmp_path / "s.bin", b"xyz")
    fsops.copy_verify_move(src, tmp_path / "d.bin", verify="size")
    assert (tmp_path / "d.bin").read_bytes() == b"xyz" and not src.exists()


def test_copy_verify_move_refuses_existing_target_and_non_file(tmp_path: Path) -> None:
    src = _write(tmp_path / "s.bin", b"S")
    dst = _write(tmp_path / "d.bin", b"D")
    with pytest.raises(FileExistsError):
        fsops.copy_verify_move(src, dst)
    assert src.read_bytes() == b"S" and dst.read_bytes() == b"D"
    (tmp_path / "folder").mkdir()
    with pytest.raises(OSError):
        fsops.copy_verify_move(tmp_path / "folder", tmp_path / "x")


def test_copy_verify_move_checksum_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _write(tmp_path / "s.bin", b"hello world")
    dst = tmp_path / "d.bin"
    real = fsops.hashlib.blake2b
    calls = {"n": 0}

    def fake(*args: object, **kwargs: object):
        calls["n"] += 1
        h = real(*args, **kwargs)
        if calls["n"] == 2:  # second digest = verification pass
            h.update(b"corruption")
        return h

    monkeypatch.setattr(fsops.hashlib, "blake2b", fake)
    with pytest.raises(OSError, match="checksum"):
        fsops.copy_verify_move(src, dst)
    assert src.read_bytes() == b"hello world" and not dst.exists()
    assert sorted(os.listdir(tmp_path)) == ["s.bin"]  # partial removed


def test_copy_verify_move_cancel_during_copy(tmp_path: Path) -> None:
    src = _write(tmp_path / "s.bin", b"x" * 10_000)
    dst = tmp_path / "d.bin"
    cancel = threading.Event()

    def on_progress(_done: int, _total: int) -> None:
        cancel.set()

    with pytest.raises(fsops.OperationCancelled):
        fsops.copy_verify_move(src, dst, chunk_size=1000, progress=on_progress, cancel=cancel)
    assert src.read_bytes() == b"x" * 10_000 and not dst.exists()
    assert sorted(os.listdir(tmp_path)) == ["s.bin"]


def test_copy_verify_move_enospc_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: usage(100, 100, 10))
    src = _write(tmp_path / "s.bin", b"data")
    (tmp_path / "out").mkdir()
    with pytest.raises(OSError) as info:
        fsops.copy_verify_move(src, tmp_path / "out" / "d.bin")
    assert info.value.errno == errno.ENOSPC
    assert os.listdir(tmp_path / "out") == [] and src.exists()


def test_partial_name_is_at_most_255_bytes() -> None:
    name = fsops._partial_name("é" * 120 + ".mkv")
    assert len(name.encode("utf-8")) <= 255 and name.startswith(fsops.PARTIAL_PREFIX)


def test_make_dirs_returns_created_top_down(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    created = fsops.make_dirs(tmp_path / "a" / "b" / "c")
    assert created == [tmp_path / "a" / "b", tmp_path / "a" / "b" / "c"]
    assert fsops.make_dirs(tmp_path / "a" / "b") == []


def test_make_dirs_not_a_directory(tmp_path: Path) -> None:
    _write(tmp_path / "file")
    with pytest.raises(NotADirectoryError):
        fsops.make_dirs(tmp_path / "file" / "sub")
    with pytest.raises(NotADirectoryError):
        fsops.make_dirs(tmp_path / "file")


def test_move_path_rename_and_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _write(tmp_path / "a.bin", b"A")
    assert fsops.move_path(src, tmp_path / "b.bin", verify="size") == "rename"
    real = fsops._renamex

    def exdev_unless_partial(s: bytes, d: bytes, flags: int) -> None:
        if fsops.PARTIAL_PREFIX.encode() in s:
            real(s, d, flags)
        else:
            raise OSError(errno.EXDEV, "cross-device")

    monkeypatch.setattr(fsops, "_renamex", exdev_unless_partial)
    assert fsops.move_path(tmp_path / "b.bin", tmp_path / "c.bin", verify="hash") == "copy"
    assert (tmp_path / "c.bin").read_bytes() == b"A" and not (tmp_path / "b.bin").exists()
    (tmp_path / "dir").mkdir()
    with pytest.raises(OSError, match="not supported"):
        fsops.move_path(tmp_path / "dir", tmp_path / "dir2", verify="hash")
    assert (tmp_path / "dir").is_dir()


def test_stat_signature(tmp_path: Path) -> None:
    f = _write(tmp_path / "f", b"abc")
    sig = fsops.stat_signature(f)
    assert sig["size"] == 3 and sig["mtime_ns"] == f.stat().st_mtime_ns


def test_linux_copy_keeps_times_and_never_sets_the_source_mode(tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    src = _write(tmp_path / "a.mkv", b"A")
    src.chmod(0o700)
    os.utime(src, ns=(1_000_000_000, 2_000_000_000))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(fsops, "_RENAMEAT2_NR", {})  # the plain rename fallback, whatever the host
    previous = os.umask(0o002)
    try:
        fsops.copy_verify_move(src, tmp_path / "b.mkv")
    finally:
        os.umask(previous)
    st = (tmp_path / "b.mkv").stat()
    assert st.st_mtime_ns == 2_000_000_000 and st.st_mode & 0o777 == 0o664 and not src.exists()
