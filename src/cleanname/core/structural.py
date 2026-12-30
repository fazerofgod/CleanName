"""Structural changes of a plan: everything that is more than renaming a file in place (pure)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from cleanname.core.formatting import season_dir_number
from cleanname.core.library import is_collection_name
from cleanname.core.models import (ExtraCategory, ItemStatus, MediaItem, MediaType, Operation,
                                   OperationPlan, OpType)
from cleanname.core.problems import ERROR_STATUSES, explain, repair_of

_SUBTITLE_EXTS = frozenset({".srt", ".sub", ".ass", ".ssa", ".idx", ".vtt", ".sup", ".smi"})
_MAX_NAME = 40
_EXTRA_FOLDERS = frozenset(c.folder_name for c in ExtraCategory)


class ActionCategory(StrEnum):
    """Tabs of the Actions view (declaration order is the display order)."""

    ALERTS = "Errors"
    COLLECTIONS = "Collections"
    RENAMES = "Renames"
    SEASON_PACKS = "Season packs"
    MOVES = "Moves into folders"
    MERGES = "Merges"
    FOLDERS = "Folder creations"
    EXTRAS = "Extras"
    SUBTITLES = "Subtitles"
    REVIEW = "To review"


#: what each tab is about: the problem, then what Fix does
EXPLANATIONS = {
    ActionCategory.ALERTS: "These items cannot be renamed as they are. Fix gives another name to the files that clash "
                           "or reads the folder again; no file is touched. Rows without Fix need you: they say what to do.",
    ActionCategory.COLLECTIONS: "These films belong to the same saga. Fix moves them together into one "
                                "“… Collection” folder.",
    ActionCategory.RENAMES: "These names do not follow your naming format. Fix renames them where they are.",
    ActionCategory.SEASON_PACKS: "These season folders lie outside the folder of their series. Fix moves each one "
                                 "into it.",
    ActionCategory.MOVES: "These files are not in the folder of their film or season. Fix moves them there.",
    ActionCategory.MERGES: "The folder of these films or series already exists. Fix adds the new files to it; "
                           "nothing is overwritten.",
    ActionCategory.FOLDERS: "These films or series have no folder yet. Fix creates it and moves their files into it.",
    ActionCategory.EXTRAS: "These trailers and bonuses are not where Plex looks for them. Fix moves them next to "
                           "their film or series.",
    ActionCategory.SUBTITLES: "These subtitles are separated from their video. Fix moves both to the same folder.",
    ActionCategory.REVIEW: "CleanName is not sure about these names. Check them first (Select, then F2 to correct one). "
                           "Fix accepts the proposed name.",
}
NO_COLLECTION = "No films to group: CleanName found no saga with several films that are still apart."
COLLECTIONS_OFF = "Grouping films by collection is turned off."

#: categories that are not a move of :func:`structural_changes`
NOT_STRUCTURAL = (ActionCategory.ALERTS, ActionCategory.RENAMES, ActionCategory.REVIEW)


@dataclass(slots=True)
class StructuralAction:
    """One thing to do (or that goes wrong), listed in the Actions view."""

    category: ActionCategory
    media: str
    text: str
    reveal: Path  # the specific file (or season pack folder / media folder) to show in Finder
    item_ids: list[str] = field(default_factory=list)
    hint: str = ""  # how to solve it
    fixable: bool = True  # False: only the user can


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


def _new_collection(op: Operation) -> Path | None:
    """The ``… Collection`` folder that ``op`` brings a film into (None: none, or already inside)."""
    return next((p for p in op.target.parents
                 if is_collection_name(p.name) and p not in op.source.parents), None)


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
        if not _is_structural(op) or op.is_blocked:  # blocked: listed with the errors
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
            ops = e["file_ops"][into]
            collection = _new_collection(ops[0])
            if collection is not None:  # one line per film
                acts.extend(StructuralAction(
                    ActionCategory.COLLECTIONS, collection.name,
                    f"{op.source.name} → {op.target.relative_to(collection.parent).as_posix()}", op.source,
                    [op.item_id] if op.item_id else []) for op in ops)
            else:
                add(ActionCategory.MOVES, actions[-1], ops[0].source, ops)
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
    """One ALERTS action per item in error (see ``core/problems``)."""
    alerts = apply_alerts or {}
    out: list[StructuralAction] = []
    for item in items:
        known = alerts.get(str(item.source))
        if item.ignored or (item.status not in ERROR_STATUSES and known is None):
            continue
        problems = explain(item) if item.errors else []
        reason = " ".join(p.cause for p in problems) or (
            known[1] if known else _DEFAULT_ALERT.get(item.status, "The operation cannot be done"))
        out.append(StructuralAction(ActionCategory.ALERTS, item.source.parent.name or item.source.name,
                                    reason, item.source, [item.id],
                                    " ".join(dict.fromkeys(p.solution for p in problems)),
                                    repair_of(item) is not None))
    return out


def rename_actions(plan: OperationPlan, items: dict[str, MediaItem]) -> list[StructuralAction]:
    """RENAMES: names changed in place (a sidecar goes with its video), and REVIEW: uncertain names."""
    todo: dict[str, Operation] = {}
    for op in plan.selected_ops():
        if op.item_id in items and not op.is_blocked:
            todo.setdefault(op.item_id, op)
    out: list[StructuralAction] = []
    for item_id, op in todo.items():
        item = items[item_id]
        if item.status is ItemStatus.REVIEW or op.source.parent != op.target.parent or item.parent_id in todo:
            continue
        out.append(StructuralAction(ActionCategory.RENAMES, item.source.parent.name,
                                    f"{op.source.name} → {op.target.name}", op.source, [item_id]))
    for item in items.values():
        if item.status is not ItemStatus.REVIEW or item.ignored:
            continue
        op = todo.get(item.id)
        text = f"{item.source.name} → {op.target.name}" if op else item.source.name
        out.append(StructuralAction(ActionCategory.REVIEW, item.source.parent.name, text, item.source, [item.id],
                                    "; ".join(dict.fromkeys(item.warnings)), op is not None))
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
    """Everything to do per origin, plus ``ALL_SHORTCUTS`` (every origin but None)."""
    if structural is None:
        structural = structural_by_origin(plan, {i.id: i.origin for i in items})
    out: dict[str | None, list[StructuralAction]] = {
        origin: [a for c in changes for a in c.items] for origin, changes in structural.items()}
    by_id = {i.id: i for i in items}
    for action in (*rename_actions(plan, by_id), *alert_actions(items, apply_alerts)):
        origin = by_id[action.item_ids[0]].origin
        out.setdefault(origin, []).append(action)
        if origin is not None:
            out.setdefault(ALL_SHORTCUTS, []).append(action)
    return out
