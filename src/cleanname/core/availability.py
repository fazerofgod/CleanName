"""Is a shortcut folder reachable? Blocking disk calls: run them off the UI thread (pure, no Qt)."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path


def check_available(paths: Iterable[str | Path]) -> dict[str, bool]:
    """``{path: is a directory}`` for each path. May block for a long time on an unreachable volume."""
    out: dict[str, bool] = {}
    for path in paths:
        try:
            out[str(path)] = Path(path).is_dir()
        except OSError:
            out[str(path)] = False
    return out
