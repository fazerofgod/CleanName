"""Persisted content results of the shortcuts (``shortcuts_state.json``, no Qt).

For every shortcut (bookmark folder) the last Verify outcome is kept: when it ran, how many groups
had to be renamed or were already compliant, how many files were scanned, whether the folder was
missing, and ``pending`` (paths, relative to the shortcut, of the items that had to be renamed).
The file is rewritten atomically and a broken file never raises: it simply yields an empty state.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from cleanname.core.config import app_support_dir

log = logging.getLogger(__name__)

STATE_VERSION = 1
MAX_NEW_PER_SHORTCUT = 50


def shortcut_state_path() -> Path:
    return app_support_dir() / "shortcuts_state.json"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(slots=True)
class ShortcutRecord:
    """Result of the last content verification of one shortcut."""

    last_verified: str = ""  # ISO 8601
    to_rename: int = 0  # groups that must be renamed
    compliant: int = 0  # groups already in Plex form
    files_scanned: int = 0
    missing: bool = False  # the folder no longer existed
    pending: list[str] = field(default_factory=list)  # relative paths of the items to rename
    mount_url: str | None = None  # network volumes: URL to mount it again (never a password)
    dev: int | None = None  # st_dev of the shortcut when it was last reachable

    def verified_at(self) -> datetime | None:
        try:
            return datetime.fromisoformat(self.last_verified)
        except ValueError:
            return None


def _record_from(data: object) -> ShortcutRecord | None:
    if not isinstance(data, dict):
        return None
    pending = data.get("pending")
    if not isinstance(pending, list) or not all(isinstance(p, str) for p in pending):
        pending = []

    def number(key: str) -> int:
        value = data.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    stamp = data.get("last_verified")
    url, dev = data.get("mount_url"), data.get("dev")
    return ShortcutRecord(
        last_verified=stamp if isinstance(stamp, str) else "",
        to_rename=number("to_rename"), compliant=number("compliant"),
        files_scanned=number("files_scanned"), missing=data.get("missing") is True,
        pending=list(pending), mount_url=url if isinstance(url, str) and url else None,
        dev=dev if isinstance(dev, int) and not isinstance(dev, bool) else None)


class ShortcutState:
    """In-memory view of ``shortcuts_state.json``: shortcut path -> :class:`ShortcutRecord`."""

    def __init__(self, records: Mapping[str, ShortcutRecord] | None = None) -> None:
        self.records: dict[str, ShortcutRecord] = dict(records or {})

    def get(self, path: str | Path) -> ShortcutRecord | None:
        return self.records.get(str(path))

    def set(self, path: str | Path, record: ShortcutRecord) -> None:
        self.records[str(path)] = record

    def remove(self, path: str | Path) -> None:
        self.records.pop(str(path), None)

    def prune(self, keep: Iterable[str | Path]) -> bool:
        """Drop the records of shortcuts that no longer exist; True when something was removed."""
        wanted = {str(k) for k in keep}
        doomed = [k for k in self.records if k not in wanted]
        for key in doomed:
            del self.records[key]
        return bool(doomed)

    def remap(self, moves: Iterable[tuple[str | Path, str | Path]]) -> bool:
        """Follow shortcuts that were renamed or moved (same rule as the bookmarks)."""
        changed = False
        for old, new in moves:
            record = self.records.pop(str(old), None)
            if record is not None:
                self.records[str(new)] = record
                changed = True
        return changed

    def forget_done(self, sources: Iterable[Path]) -> bool:
        """Drop from ``pending`` the items an Apply/Undo has just renamed (paths before the rename)."""
        changed = False
        for key, record in self.records.items():
            if not record.pending:
                continue
            base = Path(key)
            done = set()
            for source in sources:
                if source == base:
                    done.add(".")
                elif base in source.parents:
                    done.add(str(source.relative_to(base)))
            remaining = [p for p in record.pending if p not in done]
            if len(remaining) != len(record.pending):
                record.pending = remaining
                if not remaining:
                    record.to_rename = 0
                changed = True
        return changed

    def new_items(self, previous: ShortcutState) -> dict[str, list[str]]:
        """Pending items that were not pending in ``previous`` (shortcut -> relative paths)."""
        out: dict[str, list[str]] = {}
        for key, record in self.records.items():
            old = previous.get(key)
            seen = set(old.pending) if old is not None else set()
            fresh = [p for p in record.pending if p not in seen]
            if fresh:
                out[key] = fresh
        return out

    def copy(self) -> ShortcutState:
        return ShortcutState({k: ShortcutRecord(**asdict(v)) for k, v in self.records.items()})


def tooltip_text(record: ShortcutRecord, formatted_date: str) -> str:
    """``Last refreshed <date> — N to rename · M compliant`` (the caller formats the local date)."""
    return (f"Last refreshed {formatted_date} — {record.to_rename} to rename · "
            f"{record.compliant} compliant")


def load_shortcut_state(path: Path | None = None) -> ShortcutState:
    path = path or shortcut_state_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ShortcutState()
    except (OSError, ValueError) as exc:  # unreadable or corrupt: start again from nothing
        log.warning("Ignoring unreadable shortcut state %s: %s", path, exc)
        return ShortcutState()
    shortcuts = data.get("shortcuts") if isinstance(data, dict) else None
    if not isinstance(shortcuts, dict):
        return ShortcutState()
    records = {k: r for k, v in shortcuts.items() if isinstance(k, str) and (r := _record_from(v))}
    return ShortcutState(records)


def save_shortcut_state(state: ShortcutState, path: Path | None = None) -> None:
    """Atomically write the state (temporary file, fsync, rename)."""
    path = path or shortcut_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"version": STATE_VERSION, "shortcuts": {k: asdict(v) for k, v in state.records.items()}},
        indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
