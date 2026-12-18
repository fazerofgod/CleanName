"""Recover the on-disk spelling of a path (Unicode normalization). Disk access: worker threads only.

SMB shares list accented names in NFD while Qt (drops) hands out NFC: such a path does not exist on
those volumes (``lstat`` -> ENOENT) although the file is there.
"""
from __future__ import annotations

import os
import unicodedata
from pathlib import Path


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def on_disk_path(path: str | Path) -> Path:
    """``path`` as spelled on disk: itself when it exists, else its NFD / NFC spelling, else the
    path rebuilt component by component (a missing one is matched against the listing of its parent
    by NFC equality). The original path is returned when nothing matches."""
    original = Path(path)
    text = str(original)
    if os.path.lexists(text):
        return original
    for form in ("NFD", "NFC"):
        other = unicodedata.normalize(form, text)
        if other != text and os.path.lexists(other):
            return Path(other)
    current = Path(original.anchor) if original.anchor else Path()
    parts = original.parts[1:] if original.anchor else original.parts
    for position, part in enumerate(parts):
        candidate = current / part
        if os.path.lexists(str(candidate)):
            current = candidate
            continue
        try:
            names = os.listdir(str(current) if str(current) else ".")
        except OSError:
            return original
        wanted = _nfc(part)
        match = next((n for n in names if _nfc(n) == wanted), None)
        if match is None:
            return original
        current = current / match
    return current
