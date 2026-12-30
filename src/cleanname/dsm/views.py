"""What the service sends to the UI (docs/DSM_API.md), built from the session."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from cleanname.core.cleanup import CleanupReport
from cleanname.core.cleanup_view import action_label, default_selection, group_candidates, location
from cleanname.core.config import Settings
from cleanname.core.inplace import content_key, content_label, is_video, transformed_name, type_filter_key
from cleanname.core.library_index import SizeNode
from cleanname.core.models import STATUS_LABELS, MediaItem, valid_added
from cleanname.core.problems import explain
from cleanname.core.session import RowNode, Session, walk_rows
from cleanname.core.shortcut_state import ShortcutState
from cleanname.core.structural import (
    ALL_SHORTCUTS,
    COLLECTIONS_OFF,
    EXPLANATIONS,
    NO_COLLECTION,
    ActionCategory,
    StructuralAction,
    actions_by_origin,
)

#: prefix of a Folders view id: its check box drives the folder alone, the Files view row drives its content too
FOLDER_ID = "dir:"
_ALWAYS = frozenset({"id", "name", "depth", "status", "status_label"})


@dataclass(slots=True)
class View:
    rows: list[dict] = field(default_factory=list)
    folders: list[dict] = field(default_factory=list)
    owners: dict[str, list[str]] = field(default_factory=dict)  # row id -> items its check box drives
    pending: dict[str, int] = field(default_factory=lambda: {"files": 0, "folders": 0})
    counts: dict[str, int] = field(default_factory=dict)
    tabs: list[dict] = field(default_factory=list)
    actions: dict[str, StructuralAction] = field(default_factory=dict)  # action id -> action
    shortcuts: list[dict] = field(default_factory=list)  # without "magic": the watcher's settings say it
    collections_active: bool = False
    dependents: dict = field(default_factory=dict)  # ``Session.dependents_by_folder`` of this list
    revision: int = 0

    def content(self) -> tuple:
        """Everything whose change moves ``revision``."""
        return (self.rows, self.folders, self.pending, self.tabs, self.shortcuts, self.collections_active)


def changes(item: MediaItem) -> bool:
    return item.target_path is not None and item.target_path != item.source


def _compact(row: dict) -> dict:
    """Without the fields at their default (the window fills them in): a long list stays light."""
    return {k: v for k, v in row.items() if k in _ALWAYS or v not in (False, 0, "", [], None)}


def _message(item: MediaItem) -> str:
    return "; ".join(dict.fromkeys([*item.errors, *item.warnings]))


def _status(item: MediaItem) -> dict[str, str]:
    return {"status": item.status.value, "status_label": "Ignored" if item.ignored else STATUS_LABELS[item.status]}


def recheck(view: View, s: Session, requested: list[str]) -> tuple[View, dict[str, bool]]:
    """``view`` after the checks changed, and ``{id: checked}`` of the rows that changed or were asked.

    Names, statuses and actions do not depend on the checks: they are shared with ``view``, which is
    never modified (only the rows that change are copied).
    """
    by_id = s.item_map()
    states: dict[str, bool] = {}
    asked = set(requested)
    answer: dict[str, bool] = {}

    def checked(item_id: str) -> bool:
        if item_id not in states:
            states[item_id] = s.is_checked(by_id[item_id], by_id, dependents=view.dependents)
        return states[item_id]

    def update(rows: list[dict]) -> list[dict]:
        out = []
        for row in rows:
            was = row.get("checked", False)
            owners = view.owners.get(row["id"])
            now = bool(owners) and all(map(checked, owners))
            if now != was:
                row = {**row, "checked": True} if now else {k: v for k, v in row.items() if k != "checked"}
            if now != was or row["id"] in asked:
                answer[row["id"]] = now
            out.append(row)
        return out

    rows, folders = update(view.rows), update(view.folders)
    files, dirs = s.count_breakdown(s.accepted_ids())
    return replace(view, rows=rows, folders=folders, pending={"files": files, "folders": dirs},
                   revision=view.revision + 1), answer


def shortcut_entries(s: Session, state: ShortcutState) -> list[dict]:
    out = []
    for path in s.bookmarks:
        record = state.get(path)
        loaded = path in s.loaded_origins
        when = record.verified_at() if record else None
        out.append({
            "path": path, "name": Path(path).name or path,
            "count": s.origin_counts(path)[0] if loaded else record.to_rename if record else 0,
            "scanned": loaded or (when is not None and not record.missing),
            "verified_at": when.timestamp() if when else None,
            "available": Path(path).is_dir() and s.is_origin_available(path),
        })
    return out


def build_view(s: Session, state: ShortcutState) -> View:
    by_id = s.item_map()
    dependents = s.dependents_by_folder(by_id)
    dirs = {i.source: i for i in s.items if i.is_dir}
    moves = {src: i.target_path for src, i in dirs.items() if changes(i)}
    view = View(collections_active=s.settings.collections.active, dependents=dependents)

    def checks(row_id: str, owners: Iterable[MediaItem]) -> dict[str, bool]:
        checkable = {o.id: o for o in (s.check_owner(i, by_id) for i in owners) if s.is_checkable(o, by_id)}
        view.owners[row_id] = list(checkable)
        return {"checkable": bool(checkable), "checked": bool(checkable) and all(
            s.is_checked(o, by_id, dependents=dependents) for o in checkable.values())}

    def new_name(item: MediaItem) -> str:
        return transformed_name(item, moves, show_moves=True) if changes(item) else ""

    def add(item: MediaItem, depth: int, row_id: str, owners: list[MediaItem], *, folder: bool,
            can_rename: bool, count: int, types: list[str]) -> None:
        added = valid_added(item.added)
        view.rows.append(_compact({
            "id": row_id, "depth": depth, "folder": folder, "is_dir": item.is_dir, "count": count,
            "origin": item.origin or "", "name": item.source.name, "folder_path": str(item.source.parent),
            "new_name": new_name(item), "type": content_key(item) or "", "type_label": content_label(item),
            "types": types, "can_type": is_video(item), "can_rename": can_rename, **checks(row_id, owners),
            **_status(item), "ignored": item.ignored, "added": added / 1e9 if added else None,
            "size": None if item.is_dir else item.size, "message": _message(item),
            "problems": [{"cause": p.cause, "solution": p.solution} for p in explain(item)] if item.errors else [],
        }))

    def walk(node: RowNode, depth: int, linked: bool) -> None:
        if node.group is None:
            types = [type_filter_key(node.item)] + (["linked"] if linked or node.children else [])
            add(node.item, depth, node.item.id, [node.item], folder=False, can_rename=True, count=0, types=types)
        else:
            real = dirs.get(node.item.source)
            below = [r for r in walk_rows(node.children) if r.group is None]
            types = dict.fromkeys(type_filter_key(r.item) for r in below)
            if any(r.children for r in below):
                types["linked"] = None
            add(real or node.item, depth, (real or node.item).id,
                [*([real] if real else []), *(r.item for r in below)], folder=True, can_rename=real is not None,
                count=len(below), types=list(types))
        for child in node.children:
            walk(child, depth + 1, node.group is None)

    for root in s.tree():
        walk(root, 0, False)
    for src, item in dirs.items():  # a renamed folder without any row must not be applied unseen
        if src in moves and item.id not in view.owners:
            add(item, 0, item.id, [item], folder=False, can_rename=True, count=0, types=[type_filter_key(item)])

    folder_rows = s.folder_rows()
    created = {f.path for f in folder_rows if f.item is None}
    for f in folder_rows:
        if f.item is not None:
            row_id = FOLDER_ID + f.item.id
            view.folders.append(_compact({
                "id": row_id, "origin": f.origin or "", "name": f.path.name, "folder_path": str(f.path.parent),
                "new_name": new_name(f.item), **checks(row_id, [f.item]), **_status(f.item),
                "message": _message(f.item)}))
            continue
        base = f.path.parent
        while base in created:
            base = base.parent
        view.folders.append(_compact({
            "id": f"{FOLDER_ID}new:{f.path}", "origin": f.origin or "", "name": f.path.name,
            "folder_path": str(base), "new_name": f.path.relative_to(base).as_posix(), "checkable": False,
            "checked": False, "status": "ready", "status_label": "To create", "message": ""}))

    files = [r for r in view.rows if not r.get("folder")]
    by_status = Counter("ignored" if r.get("ignored") else r["status"] for r in files)
    view.counts = {"total": len(files), "ready": by_status["ready"], "review": by_status["review"],
                   "error": by_status["error"] + by_status["conflict"] + by_status["failed"],
                   "unchanged": by_status["unchanged"], "excluded": by_status["excluded"],
                   "ignored": by_status["ignored"]}
    files_n, folders_n = s.count_breakdown(s.accepted_ids())
    view.pending = {"files": files_n, "folders": folders_n}
    _add_tabs(view, s, by_id)
    view.shortcuts = shortcut_entries(s, state)
    return view


def _add_tabs(view: View, s: Session, by_id: dict[str, MediaItem]) -> None:
    found = s.actions_by_origin
    if found is None:
        found = actions_by_origin(s.plan, s.items, s.apply_alerts) if s.plan is not None else {}
    actions = found.get(ALL_SHORTCUTS, [])
    for category in ActionCategory:
        entries = []
        for action in (a for a in actions if a.category is category):
            ident = str(len(view.actions))
            view.actions[ident] = action
            owner = next((by_id[i] for i in action.item_ids if i in by_id), None)
            entries.append({"id": ident, "media": action.media, "folder": str(Path(action.reveal).parent),
                            "text": action.text, "hint": action.hint, "fixable": action.fixable,
                            "origin": (owner.origin or "") if owner else "", "path": str(action.reveal),
                            "item_ids": action.item_ids})
        if not entries and category is not ActionCategory.COLLECTIONS:
            continue
        off = category is ActionCategory.COLLECTIONS and not view.collections_active
        view.tabs.append({
            "key": category.name.lower(), "title": category.value, "actions": entries,
            "explanation": COLLECTIONS_OFF if off else NO_COLLECTION if not entries else EXPLANATIONS[category]})


def cleanup_answer(ident: int, report: CleanupReport, settings: Settings) -> tuple[dict[str, Any], dict]:
    """``(answer of the cleanup read, entry id -> candidate)``."""
    selected = default_selection(report, settings)
    entries: dict = {}

    def entry(c) -> dict:
        key = str(len(entries))
        entries[key] = c
        return {"id": key, "name": c.name, "location": location(c), "size": c.size, "is_dir": c.is_dir,
                "rule": c.rule, "action_label": action_label(c, settings.cleanup.action),
                "selected": str(c.path) in selected}

    groups = [{"level": g.level, "title": g.title, "categories": [
        {"key": cat.category, "title": cat.title, "entries": [entry(c) for c in cat.items]}
        for cat in g.categories]} for g in group_candidates(report)]
    return {
        "id": ident, "scanned": report.scanned, "partial": report.partial, "partial_reason": report.partial_reason,
        "warnings": list(report.warnings), "notes": [f"{k}: {v}" for k, v in report.root_notes.items()],
        "default_action": settings.cleanup.action, "groups": groups,
        "protected": [{"name": c.name, "location": location(c), "rule": c.rule} for c in report.protected],
        "errors": [{"name": c.name, "location": location(c), "message": c.message} for c in report.errors],
    }, entries


def size_node(node: SizeNode, shortcut: str) -> dict[str, Any]:
    return {"name": node.name, "path": f"{shortcut}/{node.relpath}" if node.relpath else shortcut,
            "size": node.size, "is_dir": node.is_dir,
            "children": [size_node(child, shortcut) for child in node.children]}
