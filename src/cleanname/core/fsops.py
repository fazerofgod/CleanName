"""Low-level, safe filesystem primitives: no-replace rename, verified copy-move, mkdir tracking.

Nothing here ever overwrites an existing path.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import platform
import secrets
import shutil
import sys
import threading
import unicodedata
from collections.abc import Callable
from pathlib import Path

RENAME_EXCL = 0x00000004
# Linux (Synology): renameat2 goes through syscall(2), glibc 2.26 has no wrapper for it.
_RENAMEAT2_NR = {"x86_64": 316, "aarch64": 276}
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
CHUNK_SIZE = 8 * 1024 * 1024
FREE_SPACE_MARGIN = 64 * 1024 * 1024
MAX_NAME_BYTES = 255
PARTIAL_PREFIX = ".cleanname-partial-"
TMP_PREFIX = ".cleanname-tmp-"

_FALLBACK_ERRNOS = frozenset({errno.ENOTSUP, errno.EINVAL, errno.ENOSYS})
_libc: ctypes.CDLL | None = None


class CrossDeviceError(OSError):
    """Source and destination are on different volumes (EXDEV)."""


class OperationCancelled(Exception):
    """The user cancelled the running operation."""


def _renamex(src: bytes, dst: bytes, flags: int) -> None:
    """No-replace rename: ``renamex_np`` on macOS, ``renameat2`` on Linux.

    Raise OSError(errno) on failure, AttributeError if unavailable. Linux ignores ``flags`` (macOS
    values) and always passes RENAME_NOREPLACE.
    """
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux"):
        number = _RENAMEAT2_NR.get(platform.machine())
        if number is None:
            raise AttributeError("renameat2: unknown syscall number for this machine")
        func = _libc.syscall
        func.argtypes = [ctypes.c_long, ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                         ctypes.c_char_p, ctypes.c_uint]
        func.restype = ctypes.c_long
        status = func(number, _AT_FDCWD, src, _AT_FDCWD, dst, _RENAME_NOREPLACE)
    else:
        func = _libc.renamex_np  # AttributeError when the symbol is missing
        func.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        func.restype = ctypes.c_int
        status = func(src, dst, flags)
    if status != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def is_case_only(src: Path, dst: Path) -> bool:
    """Same folder, names equal ignoring case, and both paths are the very same file."""
    if src.parent != dst.parent or src.name == dst.name:
        return False
    # NFC first: a name read from SMB is often NFD while the planned name is NFC.
    if (unicodedata.normalize("NFC", src.name).casefold()
            != unicodedata.normalize("NFC", dst.name).casefold()):
        return False
    try:
        return os.path.samefile(src, dst)
    except OSError:
        return False


def _fallback_rename(src: Path, dst: Path) -> None:
    # Small race window: dst may appear between lexists() and os.rename(); the atomic path
    # (renamex_np / renameat2, see _renamex) is preferred and only unavailable on odd filesystems.
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
    os.rename(src, dst)


def rename_no_replace(src: Path, dst: Path) -> None:
    """Rename ``src`` to ``dst`` without ever replacing an existing ``dst``."""
    src, dst = Path(src), Path(dst)
    if is_case_only(src, dst):
        tmp = src.with_name(f"{TMP_PREFIX}{secrets.token_hex(4)}")
        os.rename(src, tmp)
        try:
            os.rename(tmp, dst)
        except BaseException:
            try:
                os.rename(tmp, src)
            except OSError:
                pass
            raise
        return
    try:
        _renamex(os.fsencode(src), os.fsencode(dst), RENAME_EXCL)
        return
    except AttributeError:
        _fallback_rename(src, dst)
        return
    except OSError as exc:
        err = exc.errno or 0
    if err == errno.EEXIST:
        raise FileExistsError(err, os.strerror(err), str(dst))
    if err == errno.EXDEV:
        raise CrossDeviceError(err, os.strerror(err), str(src), None, str(dst))
    if err in _FALLBACK_ERRNOS:
        _fallback_rename(src, dst)
        return
    raise OSError(err, os.strerror(err), str(src), None, str(dst))


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _partial_name(name: str) -> str:
    prefix = f"{PARTIAL_PREFIX}{secrets.token_hex(4)}-"
    room = MAX_NAME_BYTES - len(prefix.encode())
    raw = name.encode("utf-8")[-room:] if len(name.encode("utf-8")) > room else name.encode("utf-8")
    return prefix + raw.decode("utf-8", errors="ignore")


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()


def copy_verify_move(
    src: Path, dst: Path, *, verify: str = "hash", chunk_size: int = CHUNK_SIZE,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """Copy ``src`` to ``dst`` via a partial file, verify it, then delete ``src``.

    ``verify`` is ``"size"`` or ``"hash"`` (BLAKE2b re-read). On any failure or cancellation the
    partial file is removed and the source is left intact.
    """
    src, dst = Path(src), Path(dst)
    if not src.is_file() or src.is_symlink():
        raise OSError(errno.EINVAL, "source is not a regular file", str(src))
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
    before = src.stat()
    size = before.st_size
    if shutil.disk_usage(dst.parent).free < size + FREE_SPACE_MARGIN:
        raise OSError(errno.ENOSPC, "not enough free space on destination", str(dst.parent))
    partial = dst.parent / _partial_name(dst.name)
    # DSM (Linux) shares carry ACLs that a chmod removes: inherit them, copy the times only.
    linux = sys.platform.startswith("linux")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if linux else 0o600)
    try:
        digest = hashlib.blake2b()
        copied = 0
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            while True:
                _check_cancel(cancel)
                chunk = inp.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
                copied += len(chunk)
                if progress is not None:
                    progress(copied, size)
            out.flush()
            os.fsync(out.fileno())
        if linux:
            os.utime(partial, ns=(before.st_atime_ns, before.st_mtime_ns))
        else:
            shutil.copystat(src, partial)
        if partial.stat().st_size != size or copied != size:
            raise OSError(errno.EIO, "size mismatch after copy", str(partial))
        if verify == "hash":
            check = hashlib.blake2b()
            with open(partial, "rb") as back:
                while True:
                    _check_cancel(cancel)
                    chunk = back.read(chunk_size)
                    if not chunk:
                        break
                    check.update(chunk)
            if check.digest() != digest.digest():
                raise OSError(errno.EIO, "checksum mismatch after copy", str(partial))
        _check_cancel(cancel)
        now = src.stat()
        if (now.st_size, now.st_mtime_ns) != (size, before.st_mtime_ns):
            raise OSError(errno.EBUSY, "source changed during copy", str(src))
        rename_no_replace(partial, dst)
    except BaseException:
        try:
            partial.unlink()
        except OSError:
            pass
        raise
    _fsync_dir(dst.parent)
    try:
        src.unlink()
    except BaseException:
        # Source cannot be removed (read-only share...): drop our verified copy so no duplicate is left.
        try:
            dst.unlink()
        except OSError:
            pass
        raise


def make_dirs(path: Path, *, on_create: Callable[[Path], None] | None = None,
              known: set[Path] | None = None) -> list[Path]:
    """Create the missing ancestors of ``path`` (and itself), top-down; return those created.

    ``on_create`` is called right after each directory is created, so callers can journal
    directories even when a later one fails. ``known``: directories already created or seen in this
    run (memo shared by the calls of one execution; filled here).
    """
    path = Path(path)
    if known is not None and path in known:
        return []
    missing: list[Path] = []
    current = path
    while current not in (known or ()) and not os.path.lexists(current):
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    if (known is None or current not in known) and os.path.lexists(current) and not os.path.isdir(current):
        raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(current))
    created: list[Path] = []
    for directory in reversed(missing):
        try:
            os.mkdir(directory)
        except FileExistsError:
            if not os.path.isdir(directory):
                raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(directory))
            continue
        created.append(directory)
        if known is not None:
            known.add(directory)
        if on_create is not None:
            on_create(directory)
    if known is not None:
        known.add(path)
        known.add(current)
    return created


def move_path(
    src: Path, dst: Path, *, verify: str = "hash",
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
) -> str:
    """Move ``src`` to ``dst``; return ``"rename"`` or ``"copy"`` (cross-volume, verified)."""
    try:
        rename_no_replace(src, dst)
        return "rename"
    except CrossDeviceError:
        if os.path.isdir(src) and not os.path.islink(src):
            raise OSError(errno.EXDEV, "moving a folder across volumes is not supported",
                          str(src)) from None
        copy_verify_move(src, dst, verify=verify, progress=progress, cancel=cancel)
        return "copy"


def stat_signature(path: Path) -> dict[str, int]:
    """Size and mtime (ns) of ``path``."""
    st = os.stat(path)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
