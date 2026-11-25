"""« Reveal in Finder »: one helper for every entry point (menus, panels, Actions page)."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import QProcess

from cleanname.core import volume_state

log = logging.getLogger(__name__)


def resolve_reveal_path(path: str | os.PathLike[str], fallbacks: Iterable[str | os.PathLike[str]] = ()) -> Path | None:
    """The path to show: ``path`` itself, else the first existing fallback (e.g. the source of a
    virtual group row's first child), else the nearest existing parent. ``lexists``: a broken
    symlink is still shown. A path under /Volumes is never stat'ed here (UI thread): only one on a volume
    known to be unreachable is refused, and Finder itself tells what it cannot show."""
    for candidate in (path, *fallbacks):
        p = Path(candidate)
        if volume_state.ui_lexists(p):
            return p
    for candidate in (path, *fallbacks):
        for parent in Path(candidate).parents:
            if parent != Path(parent.anchor) and volume_state.ui_lexists(parent):
                return parent
    return None


def reveal_in_finder(path: str | os.PathLike[str], *, fallbacks: Iterable[str | os.PathLike[str]] = (),
                     window=None) -> bool:
    """Run ``open -R <path>`` detached (the path is its own argv element: spaces, accents and
    /Volumes paths are safe). Logs a warning on failure; ``window`` (a QMainWindow) gets a status
    message."""
    target = resolve_reveal_path(path, fallbacks)

    def say(text: str) -> None:
        bar = window.statusBar() if window is not None and hasattr(window, "statusBar") else None
        if bar is not None:
            bar.showMessage(text, 6000)

    if target is None:
        log.warning("reveal in Finder: %s does not exist (nor any parent)", path)
        say(f"Cannot reveal {Path(path).name or path}: it does not exist.")
        return False
    try:
        result = QProcess.startDetached("open", ["-R", str(target)])
    except Exception:  # noqa: BLE001 - never let a menu action raise
        log.warning("reveal in Finder failed for %s", target, exc_info=True)
        say(f"Could not reveal {target.name} in Finder.")
        return False
    started = result[0] if isinstance(result, tuple) else bool(result)  # some bindings return (ok, pid)
    if not started:
        log.warning("reveal in Finder: could not start 'open -R %s'", target)
        say(f"Could not reveal {target.name} in Finder.")
        return False
    say(f"Revealed {target.name} in Finder." if target == Path(path) else f"Revealed {target.name} in Finder (closest existing folder).")
    return True
