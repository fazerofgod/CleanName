"""What the app last knew of a folder's reachability, readable from any thread without touching the disk (no Qt).

The volume monitor (its own thread) writes what its probes find; the UI only reads, so a hung network mount
can never freeze it. Every path under ``/Volumes/<name>`` shares one volume-level answer (one probe per mount,
however many shortcuts live on it) besides the answer for the folder itself.
"""

from __future__ import annotations

import enum
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from cleanname.core import volumes

log = logging.getLogger(__name__)


class Reach(enum.Enum):
    """What is known of a path: nothing yet, reachable, or not."""

    UNKNOWN = "unknown"
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


def on_volume(path: str | Path) -> bool:
    """Is ``path`` under ``/Volumes/<name>`` (a mount that may hang)? Pure string work, no I/O."""
    return volumes.volume_root(path) is not None


def volume_key(path: str | Path) -> str:
    """The unit of reachability: ``/Volumes/<name>`` for a path on a volume, else the path itself."""
    root = volumes.volume_root(path)
    return str(root) if root is not None else str(path)


class VolumeStateCache:
    """Thread-safe last answers (reachable or not, and when), per volume and per path. Reads never do I/O.

    A volume answered unreachable makes every path under it unreachable; a reachable volume says nothing
    about a folder on it, which has its own answer (deleted folder, a file where a folder was expected...).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._volumes: dict[str, tuple[bool, float]] = {}  # by volume key: (reachable, when)
        self._paths: dict[str, tuple[bool, float]] = {}  # by path: its own answer

    # -- reads (any thread, no I/O) ------------------------------------------------------------
    def get(self, path: str | Path) -> bool | None:
        """Reachable? ``None`` while nothing is known (the UI then says yes and asks again)."""
        p = str(path)
        key = volume_key(p)
        with self._lock:
            volume = self._volumes.get(key)
            if volume is not None and not volume[0]:
                return False  # the whole volume is gone
            own = self._paths.get(p)
            if own is not None:
                return own[0]
            if volume is not None and key == p:  # the volume root itself
                return volume[0]
        return None

    def state(self, path: str | Path) -> Reach:
        known = self.get(path)
        return Reach.UNKNOWN if known is None else Reach.AVAILABLE if known else Reach.UNAVAILABLE

    def volume(self, path: str | Path) -> bool | None:
        """The answer for the volume holding ``path`` (``None`` while unknown), whatever the folder itself says."""
        key = volume_key(path)
        with self._lock:
            entry = self._volumes.get(key) or self._paths.get(key)
        return None if entry is None else entry[0]

    def answered(self, path: str | Path) -> bool | None:
        """The path's own last answer (``None``: never tested by itself, whatever its volume says)."""
        with self._lock:
            own = self._paths.get(str(path))
        return None if own is None else own[0]

    def age(self, path: str | Path) -> float | None:
        """Seconds since the path's own answer."""
        with self._lock:
            own = self._paths.get(str(path))
        return None if own is None else self._clock() - own[1]

    def paths(self, ok: bool | None = None) -> list[str]:
        """Paths answered on their own (only the reachable / unreachable ones with ``ok``)."""
        with self._lock:
            return [p for p, (up, _at) in self._paths.items() if ok is None or up == ok]

    def due(self, up_after: float, down_after: float) -> list[str]:
        """Paths whose answer is at least ``up_after`` s old (reachable ones) or ``down_after`` s (the others)."""
        now = self._clock()
        with self._lock:
            return [p for p, (up, at) in self._paths.items() if now - at >= (up_after if up else down_after)]

    # -- writes (the probing thread) ------------------------------------------------------------
    def set_volume(self, path: str | Path, ok: bool) -> None:
        """Record the answer for the volume holding ``path``."""
        key = volume_key(path)
        with self._lock:
            before = self._volumes.get(key)
            self._volumes[key] = (bool(ok), self._clock())
        if before is None or before[0] != ok:
            log.debug("volume %s is %s", key, "reachable" if ok else "unreachable")

    def set_path(self, path: str | Path, ok: bool) -> bool | None:
        """Record the path's own answer; returns the previous one (``None`` when it had none)."""
        with self._lock:
            before = self._paths.get(str(path))
            self._paths[str(path)] = (bool(ok), self._clock())
        return None if before is None else before[0]

    def forget(self, paths: Iterable[str | Path]) -> None:
        """Drop the answers of paths nobody watches any more."""
        with self._lock:
            for path in paths:
                self._paths.pop(str(path), None)


#: the cache the window's monitor feeds (what widgets without a reference to the monitor read)
_active = VolumeStateCache()


def active() -> VolumeStateCache:
    return _active


def use(cache: VolumeStateCache) -> None:
    """Make ``cache`` the one the UI helpers read (a new monitor does it)."""
    global _active
    _active = cache


def ui_is_dir(path: str | Path, *, unknown: bool = True) -> bool:
    """``Path.is_dir`` for the UI thread: a local path asks the disk (one fast stat); a path on a volume
    never does, the monitor's answer decides (``unknown`` while it has none)."""
    if not on_volume(path):
        return Path(path).is_dir()
    known = _active.get(path)
    return unknown if known is None else known


def ui_lexists(path: str | Path) -> bool:
    """``os.path.lexists`` for the UI thread: a path on a volume is never stat'ed, only one on a volume
    known to be unreachable is refused."""
    if not on_volume(path):
        return os.path.lexists(path)
    return _active.volume(path) is not False
