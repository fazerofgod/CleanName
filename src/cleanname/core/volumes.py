"""Network volumes under ``/Volumes``: which mount a path lives on, is it reachable, remount it (no Qt).

Everything here may block on an unreachable volume: call it off the UI thread. Nothing raises, and no
password is ever handled (the macOS Keychain answers the authentication of ``mount volume``).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import re
import stat
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

VOLUMES_DIR = Path("/Volumes")
#: a stat on a hung SMB mount can block for minutes: past this, the path counts as unreachable
STAT_TIMEOUT = 2.0
#: ``mount volume`` timeout (a LAN NAS answers in a second or two; an absent one never does)
REMOUNT_TIMEOUT = 8.0
_LOCAL_FS = {"apfs", "hfs", "msdos", "exfat", "ntfs", "devfs", "autofs", "cd9660", "udf", "tmpfs"}


def volume_root(path: str | Path) -> Path | None:
    """``/Volumes/<name>`` for a path under ``/Volumes``; None for any other path."""
    parts = Path(path).parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        return Path("/", "Volumes", parts[2])
    return None


def mount_url_from(fstype: str, mntfrom: str) -> str | None:
    """URL to remount a network filesystem (``smbfs`` ``//user@host/share`` -> ``smb://user@host/share``)."""
    fstype = (fstype or "").strip().lower()
    source = (mntfrom or "").strip()
    if not source or fstype in _LOCAL_FS:
        return None
    if fstype in ("smbfs", "afpfs", "webdav") and source.startswith("//"):
        scheme = {"smbfs": "smb", "afpfs": "afp", "webdav": "https"}[fstype]
        return f"{scheme}:{source}"
    if fstype == "nfs" and ":" in source and not source.startswith("/"):
        host, _, remote = source.partition(":")
        return f"nfs://{host}/{remote.lstrip('/')}"
    if "://" in source and fstype in ("smbfs", "afpfs", "nfs", "webdav"):
        return source
    return None


_MOUNT_LINE = re.compile(r"^(?P<src>.+?) on (?P<mnt>/.*?) \((?P<fs>[^,)\s]+)")


def parse_mount_output(text: str) -> dict[str, tuple[str, str]]:
    """``/sbin/mount`` output -> ``{mountpoint: (fstype, mounted-from)}`` (unknown lines are ignored)."""
    out: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        m = _MOUNT_LINE.match(line.strip())
        if m:
            out[m["mnt"]] = (m["fs"], m["src"])
    return out


class _StatFS(ctypes.Structure):
    """macOS ``struct statfs`` (64-bit inode layout, the only one on arm64)."""

    _fields_ = [
        ("f_bsize", ctypes.c_uint32), ("f_iosize", ctypes.c_int32),
        ("f_blocks", ctypes.c_uint64), ("f_bfree", ctypes.c_uint64), ("f_bavail", ctypes.c_uint64),
        ("f_files", ctypes.c_uint64), ("f_ffree", ctypes.c_uint64),
        ("f_fsid", ctypes.c_int32 * 2), ("f_owner", ctypes.c_uint32), ("f_type", ctypes.c_uint32),
        ("f_flags", ctypes.c_uint32), ("f_fssubtype", ctypes.c_uint32),
        ("f_fstypename", ctypes.c_char * 16), ("f_mntonname", ctypes.c_char * 1024),
        ("f_mntfromname", ctypes.c_char * 1024), ("f_flags_ext", ctypes.c_uint32),
        ("f_reserved", ctypes.c_uint32 * 7),
    ]


def _statfs(path: str) -> tuple[str, str, str] | None:
    """(fstype, mounted-from, mounted-on) through libc ``statfs``; None when unavailable."""
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.dylib", use_errno=True)
        fn = getattr(libc, "statfs$INODE64", None) or libc.statfs
        fn.argtypes = [ctypes.c_char_p, ctypes.POINTER(_StatFS)]
        fn.restype = ctypes.c_int
        buf = _StatFS()
        if fn(os.fsencode(path), ctypes.byref(buf)) != 0:
            return None
        return (buf.f_fstypename.decode(errors="replace"), buf.f_mntfromname.decode(errors="replace"),
                buf.f_mntonname.decode(errors="replace"))
    except Exception:  # noqa: BLE001 - not macOS, missing symbol...
        return None


def _mount_table() -> dict[str, tuple[str, str]]:
    try:
        run = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=10, check=False)
        return parse_mount_output(run.stdout)
    except Exception:  # noqa: BLE001
        return {}


def mount_source(path: str | Path) -> str | None:
    """Remount URL of the network volume containing ``path``; None for local volumes or on failure."""
    try:
        found = _statfs(str(path))
        if found is not None:
            return mount_url_from(found[0], found[1])
        table = _mount_table()
        best = max((m for m in table if str(path) == m or str(path).startswith(m.rstrip("/") + "/")),
                   key=len, default=None)
        return mount_url_from(*table[best]) if best is not None else None
    except Exception:  # noqa: BLE001
        return None


def device_of(path: str | Path) -> int | None:
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


_hung: dict[str, threading.Thread] = {}  # probes still stuck in the kernel, by path
_hung_lock = threading.Lock()


def call_with_timeout(fn: Callable[[], bool], timeout: float, key: str) -> bool:
    """``fn()`` run in a daemon thread; False when it has not answered within ``timeout`` seconds.

    A probe of ``key`` that is still stuck from an earlier call is not started again (no pile-up of
    threads on a dead mount): the answer is False at once until it finally returns.
    """
    with _hung_lock:
        stuck = _hung.get(key)
        if stuck is not None:
            if stuck.is_alive():
                return False
            del _hung[key]
    box: list[bool] = []

    def run() -> None:
        try:
            box.append(bool(fn()))
        except Exception:  # noqa: BLE001
            box.append(False)

    thread = threading.Thread(target=run, name="cleanname-probe", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        with _hung_lock:
            _hung[key] = thread
        log.debug("probe of %s timed out after %.1f s", key, timeout)
        return False
    return box[0] if box else False


def _is_available_now(path: str | Path, expected_dev: int | None) -> bool:
    root = volume_root(path)
    if root is not None and not os.path.ismount(root):
        return False
    st = os.stat(path)
    if not stat.S_ISDIR(st.st_mode):
        return False
    return expected_dev is None or st.st_dev == expected_dev


def is_available(path: str | Path, expected_dev: int | None = None, timeout: float | None = None) -> bool:
    """Is ``path`` a reachable folder? Under ``/Volumes`` the volume must really be mounted (an empty
    mountpoint folder left behind is not it); ``expected_dev`` also pins the device. Never raises, and
    never blocks longer than ``timeout`` (default :data:`STAT_TIMEOUT`): a hung mount is unreachable."""
    try:
        return call_with_timeout(lambda: _is_available_now(path, expected_dev),
                                 STAT_TIMEOUT if timeout is None else timeout, str(path))
    except Exception:  # noqa: BLE001
        return False


def try_remount(url: str, timeout: float = REMOUNT_TIMEOUT) -> bool:
    """Ask macOS (Keychain credentials) to mount ``url``; True on success. Never raises."""
    if not url:
        return False
    escaped = url.replace("\\", "\\\\").replace('"', '\\"')
    try:
        run = subprocess.run(["osascript", "-e", f'mount volume "{escaped}"'],
                             timeout=timeout, capture_output=True, check=False)
        return run.returncode == 0
    except Exception as exc:  # noqa: BLE001 - timeout, missing osascript...
        log.debug("remount of %s failed: %s", url, exc)
        return False
