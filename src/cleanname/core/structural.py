"""Structural changes of a plan: everything that is more than renaming a file in place (pure)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from cleanname.core.formatting import season_dir_number
from cleanname.core.models import (ExtraCategory, ItemStatus, MediaItem, MediaType, Operation,
                                   OperationPlan, OpType)

_SUBTITLE_EXTS = frozenset({".srt", ".sub", ".ass", ".ssa", ".idx", ".vtt", ".sup", ".smi"})
_MAX_NAME = 40
_EXTRA_FOLDERS = frozenset(c.folder_name for c in ExtraCategory)


class ActionCategory(StrEnum):
    """Groups of the Actions view (declaration order is the display order)."""

    SEASON_PACKS = "Season packs"
    MOVES = "Moves into folders"
    MERGES = "Merges"
    FOLDERS = "Folder creations"
    EXTRAS = "Extras"
    SUBTITLES = "Subtitles"
    ALERTS = "Alerts"


@dataclass(slots=True)
class StructuralAction:
    """One thing that will happen (or goes wrong) beyond renaming a file in place."""

    category: ActionCategory
    media: str
    text: str
    reveal: Path  # the specific file (or season pack folder / media folder) to show in Finder
    item_ids: list[str] = field(default_factory=list)


@dataclass(slots=True)
class StructuralChange:
    """What must happen to one media (movie or series) besides renaming files where they are."""

    media: str  # "Breaking Bad (2008)"
    actions: list[str]  # ['move season pack "Breaking.Bad.S02…" into Breaking Bad (2008)/Season 02', ...]
    reveal: Path  # what to show in Finder: the file itself, or the season pack folder
    item_ids: list[str] = field(default_factory=list)  # rows concerned (for the Select link)
    items: list[StructuralAction] = field(default_factory=list)  # the same actions, one by one

    @property
    def text(self) -> str:
        return f"{self.media}: {' · '.join(self.actions)}"


def _short(name: str) -> str:
    return name if len(name) <= _MAX_NAME else name[:_MAX_NAME].rstrip(" .-_") + "…"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _is_structural(op: Operation) -> bool:
    return op.op_type is OpType.MOVE and op.source.parent != op.target.parent


def _media_folder(op: Operation, renames: dict[Path, Path]) -> tuple[Path, str]:
    """``(media folder, final media name)``: the folder above ``Season NN`` or an extras folder."""
    folder = op.target.parent
    while folder.parent != folder and (
            season_dir_number(folder.name) is not None or folder.name in _EXTRA_FOLDERS):
        folder = folder.parent
    name = folder.name
    for ancestor in (folder, *folder.parents):  # name after the planned folder renames
        if ancestor in renames:
            name = (renames[ancestor] / folder.relative_to(ancestor)).name
            break
    return folder, name or op.target.stem


def _under(path: Path, folder: Path) -> str:
    """``path`` relative to the parent of the media folder (``Show (Year)/Season 02``)."""
    try:
        return path.relative_to(folder.parent).as_posix()
    except ValueError:
        return path.as_posix()


def structural_changes(plan: OperationPlan) -> list[StructuralChange]:
    """Group the selected operations that are not plain in-place renames, one entry per media.

    Moves to another folder, folder creations, merges into an existing folder, season packs moved
    into ``Show (Year)/Season NN``, extras raised from a sub-folder and moved subtitles. Order
    follows the plan; media without such operation are absent.
    """
    created = set(plan.dirs_to_create)
    renames = {op.source: op.target for op in plan.selected_ops() if op.op_type is OpType.RENAME}
    media: dict[str, dict] = {}

    def entry(folder: Path, name: str, op: Operation | None) -> dict:
        key = str(folder)
        e = media.setdefault(key, {"name": name, "folder": folder, "packs": [], "files": {},
                                   "extras": [0, 0], "subs": 0, "merge": False, "created": 0,
                                   "source": None, "pack_dir": None, "ids": [], "id_set": set(),
                                   "pack_ops": [], "file_ops": {}, "extra_ops": [[], []], "sub_ops": []})
        if op is not None:
            if e["source"] is None:
                e["source"] = op.source
            if op.item_id is not None and op.item_id not in e["id_set"]:
                e["id_set"].add(op.item_id)
                e["ids"].append(op.item_id)
        return e

    for op in plan.selected_ops():
        if not _is_structural(op):
            continue
        folder, name = _media_folder(op, renames)
        e = entry(folder, name, op)
        into = _under(op.target.parent, folder)
        if season_dir_number(op.target.name) is not None and op.media_type is not MediaType.EXTRA \
                and not op.target.suffix:
            e["packs"].append(f'move season pack "{_short(op.source.name)}" into {_under(op.target, folder)}')
            e["pack_ops"].append(op)
            if e["pack_dir"] is None:
                e["pack_dir"] = op.source
        elif op.source.suffix.lower() in _SUBTITLE_EXTS:
            e["subs"] += 1
            e["sub_ops"].append(op)
        elif op.media_type is MediaType.EXTRA:
            raised = op.source.parent != op.target.parent and op.source.parent.is_relative_to(
                op.target.parent)
            e["extras"][0 if raised else 1] += 1
            e["extra_ops"][0 if raised else 1].append(op)
        else:
            e["files"].setdefault(into, []).append(op.source.name)
            e["file_ops"].setdefault(into, []).append(op)
        if folder not in created and not op.source.is_relative_to(folder):
            e["merge"] = True
    folders = {e["folder"]: e for e in media.values()}
    for d in created:  # each created dir counts for every media folder that is it or an ancestor
        for p in (d, *d.parents):
            hit = folders.get(p)
            if hit is not None:
                hit["created"] += 1
    out: list[StructuralChange] = []
    for e in media.values():
        actions: list[str] = list(e["packs"])
        acts: list[StructuralAction] = []

        def add(category: ActionCategory, text: str, reveal: Path, ops: list[Operation] | None = None) -> None:
            ids = e["ids"] if ops is None else list(dict.fromkeys(o.item_id for o in ops if o.item_id))
            acts.append(StructuralAction(category, e["name"], text, reveal, list(ids)))

        for text, pack in zip(e["packs"], e["pack_ops"], strict=True):
            add(ActionCategory.SEASON_PACKS, text, pack.source, [pack])
        for into, names in e["files"].items():
            what = f'"{_short(names[0])}"' if len(names) == 1 else f"{len(names)} files"
            actions.append(f"move {what} into {into}")
            add(ActionCategory.MOVES, actions[-1], e["file_ops"][into][0].source, e["file_ops"][into])
        if e["extras"][0]:
            actions.append(f"raise {_plural(e['extras'][0], 'extra')} from a sub-folder")
            add(ActionCategory.EXTRAS, actions[-1], e["extra_ops"][0][0].source, e["extra_ops"][0])
        if e["extras"][1]:
            actions.append(f"move {_plural(e['extras'][1], 'extra')}")
            add(ActionCategory.EXTRAS, actions[-1], e["extra_ops"][1][0].source, e["extra_ops"][1])
        if e["subs"]:
            actions.append(f"move {_plural(e['subs'], 'subtitle')}")
            add(ActionCategory.SUBTITLES, actions[-1], e["sub_ops"][0].source, e["sub_ops"])
        if e["merge"]:
            actions.append(f'merge into existing "{e["name"]}"')
            add(ActionCategory.MERGES, actions[-1], e["folder"])
        if e["created"]:
            actions.append(f"create {_plural(e['created'], 'folder')}")
            add(ActionCategory.FOLDERS, actions[-1], e["folder"])
        reveal: Path = e["pack_dir"] or e["source"]
        out.append(StructuralChange(e["name"], actions, reveal, e["ids"], acts))
    return out


_DEFAULT_ALERT = {ItemStatus.CONFLICT: "The target name is already taken or clashes with another file",
                  ItemStatus.FAILED: "The operation failed"}


def alert_actions(items: list[MediaItem], apply_alerts: dict[str, tuple[ItemStatus, str]] | None = None
                  ) -> list[StructuralAction]:
    """One ALERTS action per item in conflict or failed (plain « review » items are not listed)."""
    alerts = apply_alerts or {}
    out: list[StructuralAction] = []
    for item in items:
        known = alerts.get(str(item.source))
        if item.status not in _DEFAULT_ALERT and known is None:
            continue
        reason = known[1] if known else "; ".join(dict.fromkeys(item.errors)) or _DEFAULT_ALERT[item.status]
        out.append(StructuralAction(ActionCategory.ALERTS, item.source.parent.name or item.source.name,
                                    reason, item.source, [item.id]))
    return out


#: key of the "every shortcut" view in :func:`structural_by_origin`
ALL_SHORTCUTS = "\x00all"


def structural_by_origin(plan: OperationPlan, origin_of: dict[str, str | None]
                         ) -> dict[str | None, list[StructuralChange]]:
    """Structural changes per source, computed once: one entry per origin (None: dropped items).

    ``origin_of`` maps item ids to their origin; operations of unknown items are ignored (as when
    the plan is restricted to the items of a source). ``ALL_SHORTCUTS`` holds every origin but None.
    """
    groups: dict[str | None, list[Operation]] = {}
    for op in plan.operations:
        if op.item_id in origin_of:
            groups.setdefault(origin_of[op.item_id], []).append(op)
    out: dict[str | None, list[StructuralChange]] = {}
    for origin, ops in groups.items():
        out[origin] = structural_changes(dataclasses.replace(plan, operations=ops))
    out[ALL_SHORTCUTS] = structural_changes(dataclasses.replace(
        plan, operations=[op for op in plan.operations
                          if op.item_id in origin_of and origin_of[op.item_id] is not None]))
    return out


def actions_by_origin(plan: OperationPlan, items: list[MediaItem],
                      apply_alerts: dict[str, tuple[ItemStatus, str]] | None = None,
                      structural: dict[str | None, list[StructuralChange]] | None = None
                      ) -> dict[str | None, list[StructuralAction]]:
    """Actions (structural + alerts) per origin, plus ``ALL_SHORTCUTS`` (every origin but None)."""
    if structural is None:
        structural = structural_by_origin(plan, {i.id: i.origin for i in items})
    out: dict[str | None, list[StructuralAction]] = {
        origin: [a for c in changes for a in c.items] for origin, changes in structural.items()}
    by_origin: dict[str | None, list[MediaItem]] = {}
    for item in items:
        by_origin.setdefault(item.origin, []).append(item)
    for origin, group in by_origin.items():
        alerts = alert_actions(group, apply_alerts)
        if alerts:
            out.setdefault(origin, []).extend(alerts)
            if origin is not None:
                out.setdefault(ALL_SHORTCUTS, []).extend(alerts)
    return out
