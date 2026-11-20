"""Structural changes of a plan: everything that is more than renaming a file in place (pure)."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path

from cleanname.core.formatting import season_dir_number
from cleanname.core.models import ExtraCategory, MediaType, Operation, OperationPlan, OpType

_SUBTITLE_EXTS = frozenset({".srt", ".sub", ".ass", ".ssa", ".idx", ".vtt", ".sup", ".smi"})
_MAX_NAME = 40
_EXTRA_FOLDERS = frozenset(c.folder_name for c in ExtraCategory)


@dataclass(slots=True)
class StructuralChange:
    """What must happen to one media (movie or series) besides renaming files where they are."""

    media: str  # "Breaking Bad (2008)"
    actions: list[str]  # ['move season pack "Breaking.Bad.S02…" into Breaking Bad (2008)/Season 02', ...]
    reveal: Path  # what to show in Finder: the file itself, or the season pack folder
    item_ids: list[str] = field(default_factory=list)  # rows concerned (for the Select link)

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
                                   "source": None, "pack_dir": None, "ids": [], "id_set": set()})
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
            if e["pack_dir"] is None:
                e["pack_dir"] = op.source
        elif op.source.suffix.lower() in _SUBTITLE_EXTS:
            e["subs"] += 1
        elif op.media_type is MediaType.EXTRA:
            raised = op.source.parent != op.target.parent and op.source.parent.is_relative_to(
                op.target.parent)
            e["extras"][0 if raised else 1] += 1
        else:
            e["files"].setdefault(into, []).append(op.source.name)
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
        for into, names in e["files"].items():
            what = f'"{_short(names[0])}"' if len(names) == 1 else f"{len(names)} files"
            actions.append(f"move {what} into {into}")
        if e["extras"][0]:
            actions.append(f"raise {_plural(e['extras'][0], 'extra')} from a sub-folder")
        if e["extras"][1]:
            actions.append(f"move {_plural(e['extras'][1], 'extra')}")
        if e["subs"]:
            actions.append(f"move {_plural(e['subs'], 'subtitle')}")
        if e["merge"]:
            actions.append(f'merge into existing "{e["name"]}"')
        if e["created"]:
            actions.append(f"create {_plural(e['created'], 'folder')}")
        reveal: Path = e["pack_dir"] or e["source"]
        out.append(StructuralChange(e["name"], actions, reveal, e["ids"]))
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
