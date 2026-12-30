"""Errors of the listed items in plain words: where each one comes from and how to solve it (no Qt, no disk)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from cleanname.core.models import ItemStatus, MediaItem

ERROR_STATUSES = (ItemStatus.CONFLICT, ItemStatus.ERROR, ItemStatus.FAILED)
RENAME = "rename"  # solved by giving the item another name
REFRESH = "refresh"  # solved by reading the disk again
FIX_LABEL = "Fix Errors"


@dataclass(frozen=True, slots=True)
class Problem:
    cause: str
    solution: str
    repair: str | None = None  # RENAME, REFRESH, or None: only the user can solve it


def _exists(item: MediaItem, _message: str) -> Problem:
    target = item.target_path or item.source
    cause = f"“{target.name}” already exists in “{target.parent.name}”."
    if item.is_dir:
        return Problem(cause, "Merge the two folders in the Finder then Refresh, or type another name (F2).")
    return Problem(cause, f"{FIX_LABEL} keeps both files: this one gets another name.", RENAME)


def _duplicate(item: MediaItem, message: str) -> Problem:
    target = item.target_path or item.source
    others = list(dict.fromkeys(re.findall(r"\(also wanted by “(.+?)”\)", message)))
    who = ", ".join(f"“{o}”" for o in others[:3]) + (f" and {len(others) - 3} more" if len(others) > 3 else "")
    cause = f"{who or 'Another file'} would get the same name: “{target.name}”."
    if item.is_dir:
        return Problem(cause, "Type another name for one of the two folders (F2).")
    return Problem(cause, f"{FIX_LABEL} keeps every file: the biggest one takes the name, the others get another one.",
                   RENAME)


def _fixed(cause: str, solution: str, repair: str | None = None) -> Callable[[MediaItem, str], Problem]:
    return lambda _item, _message: Problem(cause, solution, repair)


def _permission(item: MediaItem, _message: str) -> Problem:
    folders = dict.fromkeys(f"“{p.parent}”" for p in (item.source, item.target_path or item.source))
    return Problem(f"CleanName may not write in {' or '.join(folders)}.",
                   "In the Finder: Get Info on the folder > Sharing & Permissions > Read & Write (on a NAS: the rights "
                   "of your account on the share). Then Refresh.")


_NAME_IT = ("Type the name you want (F2), or choose the right Content type.")
#: (what the message contains, explanation); a message may match several lines
_RULES: list[tuple[str, Callable[[MediaItem, str], Problem]]] = [
    (r"target already exists", _exists),
    (r"same target as another operation", _duplicate),
    (r"target is the source of another operation", _fixed(
        "The new name is still used by another file of the list, which is about to be renamed too.",
        "Click Apply, then Refresh: the name will be free. If two files swap their names, first give one of them a "
        "temporary name (F2).")),
    (r"source no longer exists|^Missing on disk|No such file", _fixed(
        "The file is no longer where it was: moved, renamed or deleted outside CleanName.",
        f"{FIX_LABEL} reads the folder again. If its disk is disconnected, connect it first.", REFRESH)),
    (r"^Changed on disk", _fixed(
        "The file changed since it was listed.", f"{FIX_LABEL} reads the folder again.", REFRESH)),
    (r"no write permission|Errno 13\]", _permission),
    (r"Errno 1\]", _fixed(
        "macOS refused the change.",
        "Allow CleanName in System Settings > Privacy & Security > Files and Folders, and check that the file is not "
        "locked (Get Info in the Finder). Then click Apply again.")),
    (r"Errno 28\]", _fixed("The destination disk is full.", "Free some space, then click Apply again.")),
    (r"Errno 30\]", _fixed("The disk is read-only.", "Use a disk you can write on, or repair it with Disk Utility.")),
    (r"target is outside|target must stay|path is outside", _fixed(
        "The new name would move the file out of its shortcut.",
        "Edit > Reset Name, or add the parent folder as a shortcut.")),
    (r"name exceeds", _fixed("The new name is too long for a disk.", "Type a shorter name (F2).")),
    (r"invalid name", _fixed("The new name is not a valid file name.", "Type another name (F2).")),
    (r"special needs an episode number", _fixed(
        "This special has no episode number.", "Type a name with S00E01 (F2), or choose an extra as Content type.")),
    (r"season unknown", _fixed("The season is not in the file name.", "Type a name with the season (F2).")),
    (r"title unknown|has no title|target unknown|release not parsed|cannot build episode name", _fixed(
        "No title can be read in the file name.", _NAME_IT)),
]


def explain(item: MediaItem) -> list[Problem]:
    """Problems of an item in error (empty otherwise); an unknown message is shown as it is."""
    if item.status not in ERROR_STATUSES and not item.errors:
        return []
    found: list[Problem] = []
    unknown = ("Conflict: the new name is already taken or clashes with another file."
               if item.status is ItemStatus.CONFLICT else "The operation cannot be done.")
    for message in item.errors or [""]:
        known = [rule(item, message) for pattern, rule in _RULES if re.search(pattern, message)]
        found += known or [Problem(message or unknown,
                                   "Refresh, then try again. The error log (⚙ menu) has the details.")]
    return list(dict.fromkeys(found))


def repair_of(item: MediaItem) -> str | None:
    """How the app can solve ALL the problems of the item, None when the user must act."""
    if item.status not in ERROR_STATUSES or item.ignored:
        return None
    kinds = {p.repair for p in explain(item)}
    if not kinds or None in kinds:
        return None
    return REFRESH if REFRESH in kinds else RENAME
