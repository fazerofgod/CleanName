"""Shared test helpers for building and fingerprinting file trees."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Slot


class _Latch(QObject):
    """UI-thread receiver: a queued connection keeps the slot (and pytest-qt timers) in the main thread."""

    def __init__(self) -> None:
        super().__init__()
        self.fired = False

    @Slot()
    def hit(self, *_args: object) -> None:
        self.fired = True


@contextmanager
def wait_worker(qtbot, signal, timeout: int = 30000) -> Iterator[None]:
    """Like ``qtbot.waitSignal`` for a worker-thread signal, without a direct (cross-thread) connection.

    ``qtbot.waitSignal`` connects a plain callable, which runs in the emitting thread and stops its
    QTimer from there ("QObject::killTimer: Timers cannot be stopped from another thread").
    """
    latch = _Latch()
    signal.connect(latch.hit, Qt.ConnectionType.QueuedConnection)
    try:
        yield
        qtbot.waitUntil(lambda: latch.fired, timeout=timeout)
    finally:
        signal.disconnect(latch.hit)
        latch.deleteLater()


def wait_idle(qtbot, window, timeout: int = 30000) -> None:
    """Wait until the window is not busy and its background plan check is done."""
    qtbot.waitUntil(lambda: not window.is_busy and not window._plan_stale, timeout=timeout)


def make_tree(root: Path, relpaths: list[str]) -> None:
    """Create empty files, and directories for entries ending with ``/``."""
    for rel in relpaths:
        path = root / rel
        if rel.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()


def snapshot_tree(root: Path) -> dict[str, tuple[bool, int, int]]:
    """Map every path under ``root`` (minus the isolated ``cleanname_home``) to ``(is_dir, size, mtime_ns)`` (``lstat``, no following)."""
    out: dict[str, tuple[bool, int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        if Path(dirpath) == root and "cleanname_home" in dirnames:
            dirnames.remove("cleanname_home")  # the isolated app home (caches) is not user media
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            st = os.lstat(p)
            out[str(p.relative_to(root))] = (p.is_dir() and not p.is_symlink(), st.st_size, st.st_mtime_ns)
    return out


REALISTIC_TREE: list[str] = [
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/The.Matrix.1999.1080p.BluRay.x264-GROUP.nfo",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Subs/English.srt",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Sample/the.matrix.1999.sample.mkv",
    "downloads/The.Matrix.1999.1080p.BluRay.x264-GROUP/Featurettes/Visual.Effects.mkv",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.en.srt",
    "downloads/Breaking.Bad.S02.1080p.BluRay.x264-GROUP/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv",
    "downloads/House.of.the.Dragon.S01E01.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv",
    "downloads/[SubsPlease] Frieren - 01 (1080p) [ABCD1234].mkv",
    "downloads/notes.txt",
    "library/Movies/",
    "library/TV Shows/Breaking Bad (2008)/",
]


def realistic_settings(root: Path, **overrides: object):
    """Settings whose library roots point into the realistic tree under ``root``."""
    from cleanname.core.config import Settings

    s = Settings()
    s.roots.movies = str(root / "library/Movies")
    s.roots.tv = str(root / "library/TV Shows")
    s.scan.folder_drop_behavior = {"clean": "contents", "rename": "contents", "organize": "contents"}
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def run_pipeline(root: Path, mode, settings=None, rules=None, paths=None):
    """scan -> analyse -> plan; returns ``(settings, items, ctx, plan)``."""
    from cleanname.core.analysis import analyze_items, make_context
    from cleanname.core.planner import build_plan
    from cleanname.core.scanner import scan

    settings = settings or realistic_settings(root)
    result = scan(paths or [root / "downloads"], settings, mode)
    ctx = make_context(settings, mode, rules)
    assert analyze_items(result.items, ctx)
    return settings, result.items, ctx, build_plan(result.items, mode, settings)


def rel_ops(plan, root: Path) -> dict[str, str]:
    """Map relative source -> relative target of every operation."""
    return {str(o.source.relative_to(root)): str(o.target.relative_to(root)) for o in plan.operations}


MATRIX = "The.Matrix.1999.1080p.BluRay.x264-GROUP"
BB = "Breaking.Bad.S02.1080p.BluRay.x264-GROUP"

#: in-place (PLEX) scenario: relative path -> size; every file gets distinct content
PLEX_TREE: dict[str, int] = {
    f"dl/{MATRIX}/{MATRIX}.mkv": 5000,
    f"dl/{MATRIX}/{MATRIX}.nfo": 30,
    f"dl/{MATRIX}/Subs/English.srt": 41,
    f"dl/{MATRIX}/Sample/the.matrix.1999.sample.mkv": 77,
    f"dl/{MATRIX}/Featurettes/Visual.Effects.mkv": 1200,
    f"dl/{MATRIX}/Gag Reel.mkv": 333,
    f"dl/{BB}/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.mkv": 901,
    f"dl/{BB}/Breaking.Bad.S02E03.1080p.BluRay.x264-GROUP.fr.srt": 52,
    f"dl/{BB}/Breaking.Bad.S02E04.1080p.BluRay.x264-GROUP.mkv": 902,
    "dl/Dune.2021.2160p.BluRay-GRP.mkv": 4000,
}


def build_plex_tree(root: Path, tree: dict[str, int] | None = None) -> Path:
    """Write ``tree`` under ``root`` with distinct contents; returns the ``dl`` folder."""
    for rel, size in (tree or PLEX_TREE).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((rel.encode() * (size // len(rel) + 1))[:size])
    return root / "dl"


def file_contents(root: Path) -> dict[str, bytes]:
    """Map the path (relative to ``root``) of every file to its bytes."""
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def dir_names(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_dir()}
