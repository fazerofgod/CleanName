"""Persistent user edits (``user_edits.json``, no Qt): names, content types, unchecked boxes, Ignore.

Everything is keyed by the absolute source path. Every change schedules an automatic save after a
short quiet time (debounce, one daemon timer); nothing is applied to the disk. A broken file yields
an empty store and the file is always rewritten atomically.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from cleanname.core.config import app_support_dir

log = logging.getLogger(__name__)

EDITS_VERSION = 1
SAVE_DELAY = 0.4  # seconds of quiet before the automatic save


def user_edits_path() -> Path:
    return app_support_dir() / "user_edits.json"


@dataclass(slots=True)
class SavedEdit:
    name: str | None = None
    content: str | None = None  # content type; "ignore" = Ignore
    unchecked: bool = False
    checked_dir: bool = False

    @property
    def empty(self) -> bool:
        return not (self.name or self.content or self.unchecked or self.checked_dir)


class UserEditsStore:
    def __init__(self, path: Path | str | None = None, *, delay: float = SAVE_DELAY) -> None:
        self.path = Path(path) if path is not None else user_edits_path()
        self.delay = delay
        self._lock = threading.RLock()
        self._timer: threading.Timer | None = None
        self._dirty = False
        self.edits: dict[str, SavedEdit] = self._load()

    # -- file ------------------------------------------------------------------------------
    def _load(self) -> dict[str, SavedEdit]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("version") != EDITS_VERSION:
                return {}
            out: dict[str, SavedEdit] = {}
            for key, raw in data.get("edits", {}).items():
                edit = SavedEdit(
                    name=raw.get("name") or None, content=raw.get("content") or None,
                    unchecked=raw.get("unchecked") is True, checked_dir=raw.get("checked_dir") is True)
                if isinstance(key, str) and not edit.empty:
                    out[key] = edit
            return out
        except (OSError, ValueError, AttributeError):
            return {}

    def flush(self) -> None:
        """Write the file now (also cancels the pending timer)."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if not self._dirty:
                return
            self._dirty = False
            payload = {"version": EDITS_VERSION, "edits": {
                k: {"name": e.name, "content": e.content, "unchecked": e.unchecked,
                    "checked_dir": e.checked_dir} for k, e in sorted(self.edits.items())}}
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".user_edits-")
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False)
                os.replace(tmp, self.path)
            except OSError as exc:
                log.warning("Could not save the user edits: %s", exc)

    def _touch(self) -> None:
        with self._lock:
            self._dirty = True
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.delay, self.flush)
            self._timer.daemon = True
            self._timer.start()

    # -- access ----------------------------------------------------------------------------
    def get(self, path: Path | str) -> SavedEdit | None:
        return self.edits.get(str(path))

    def update(self, path: Path | str, edit: SavedEdit) -> None:
        key = str(path)
        with self._lock:
            old = self.edits.get(key)
            if edit.empty:
                if old is None:
                    return
                del self.edits[key]
            elif old == edit:
                return
            else:
                self.edits[key] = edit
            self._touch()

    def remap(self, moves: Iterable[tuple[Path | str, Path | str]]) -> None:
        """Follow renames/moves (a folder move carries the entries below it)."""
        with self._lock:
            changed = False
            for old, new in moves:
                old_s, new_s = str(old), str(new)
                if old_s == new_s:
                    continue
                prefix = old_s + os.sep
                for key in [k for k in self.edits if k == old_s or k.startswith(prefix)]:
                    self.edits[new_s + key[len(old_s):]] = self.edits.pop(key)
                    changed = True
            if changed:
                self._touch()

    def purge_under(self, folder: Path | str, exists: Callable[[str], bool] = os.path.lexists) -> int:
        """Drop the entries below ``folder`` whose file no longer exists; returns how many."""
        prefix = str(folder) + os.sep
        with self._lock:
            gone = [k for k in self.edits if k.startswith(prefix) and not exists(k)]
            for key in gone:
                del self.edits[key]
            if gone:
                self._touch()
            return len(gone)
