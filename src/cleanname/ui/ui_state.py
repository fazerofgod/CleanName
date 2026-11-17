"""Persistence of the window state (geometry, columns, dock, last mode and folder)."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from cleanname.core.config import app_support_dir

log = logging.getLogger(__name__)


def ui_state_path() -> Path:
    return app_support_dir() / "ui_state.json"


def load_ui_state(path: Path | None = None) -> dict[str, Any]:
    """Read the saved state; a missing or corrupt file yields an empty dict."""
    path = path or ui_state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_ui_state(state: dict[str, Any], path: Path | None = None) -> bool:
    """Atomically write the state; never raises (returns False on failure)."""
    path = path or ui_state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".ui_state-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        log.warning("cannot save UI state to %s", path, exc_info=True)
        return False
