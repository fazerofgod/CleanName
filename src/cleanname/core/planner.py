"""Read-only planner: turns analysed items into an OperationPlan and validates it.

Nothing here writes to disk. Resolutions (suffix, version, manual target) only run on explicit call.
"""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Callable
from pathlib import Path

from cleanname.core.analysis import sidecar_follows, sidecar_name_for
from cleanname.core.associations import split_sidecar_suffix
from cleanname.core.classify import INLINE_EXTRA_RE
from cleanname.core.config import LibraryRoots, ExtensionSettings, Settings
from cleanname.core.formatting import format_sidecar_name
from cleanname.core.fsops import is_case_only
from cleanname.core.library import LibraryIndex
from cleanname.core.models import (
    Conflict,
    ConflictKind,
    FileRole,
    MediaItem,
    MediaType,
    Mode,
    OperationPlan,
    Operation,
    OpType,
    OpState,
)
from cleanname.core.normalize import to_nfc as _nfc
from cleanname.core.plex import build_movie_target

_SIDECAR_ROLES = (FileRole.SUBTITLE, FileRole.METADATA, FileRole.IMAGE)
CASE_ONLY_WARNING = "case-only rename"
MAX_NAME_BYTES = 255
_WORDS = re.compile(r"[\s._\-\[\]()]+")
_NON_RULES = frozenset({"associate", "sanitize", "empty-guard"})


class PlanCancelled(Exception):
    """Raised by a planning / validation pass whose ``cancel`` callback answered True."""


def _check(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise PlanCancelled


def _key(path: Path) -> str:
    return _nfc(str(path)).casefold()


def _key_name(name: str) -> str:
    return _nfc(name).casefold()


class _Probe:
    """Memoised read-only filesystem probes, valid for one planning / validation pass.

    Nothing is written during a pass, so an answer stays true for its whole duration; on a network
    volume this turns thousands of repeated stat calls into one per distinct path.
    """

    def __init__(self, listing: dict[Path, dict[str, str]] | None = None) -> None:
        self._isdir: dict[Path, bool] = {}
        self._lexists: dict[Path, bool] = {}
        self._access: dict[Path, bool] = {}
        self._real: dict[Path, str] = {}
        #: folders just listed by a scan (``{folder: {name: "d" | "f" | "l"}}``): answers without a disk call
        self._listing = listing or {}
        self._folded: dict[Path, set[str]] = {}

    def _from_listing(self, path: Path) -> str | None:
        """Kind of ``path`` ("d", "f", "l") or "" (absent) from the scan's listing; None: ask the disk
        (folder not listed, or a name that only matches up to case / Unicode form / a link)."""
        names = self._listing.get(path.parent)
        if names is None or path.parent == path:
            return None
        kind = names.get(path.name)
        if kind is not None:
            return kind
        folded = self._folded.get(path.parent)
        if folded is None:
            folded = self._folded[path.parent] = {_key_name(n) for n in names}
        return None if _key_name(path.name) in folded else ""

    def isdir(self, path: Path) -> bool:
        hit = self._isdir.get(path)
        if hit is None:
            kind = self._from_listing(path)
            hit = self._isdir[path] = os.path.isdir(path) if kind in (None, "l") else kind == "d"
        return hit

    def lexists(self, path: Path) -> bool:
        hit = self._lexists.get(path)
        if hit is None:
            kind = self._from_listing(path)
            hit = self._lexists[path] = os.path.lexists(path) if kind is None else kind != ""
        return hit

    def writable(self, path: Path) -> bool:
        hit = self._access.get(path)
        if hit is None:
            hit = self._access[path] = os.access(path, os.W_OK)
        return hit

    def realpath(self, path: Path) -> str:
        """``os.path.realpath`` with the parent folder resolved once (leaf links still followed)."""
        hit = self._real.get(path)
        if hit is not None:
            return hit
        parent = path.parent
        name = path.name
        if parent == path or name in ("", ".", ".."):
            result = os.path.realpath(path)
        else:
            candidate = os.path.join(self.realpath(parent), name)
            if self.lexists(path) and os.path.islink(candidate):
                result = os.path.realpath(path)  # the leaf is a link: let the OS resolve it
            else:
                result = candidate
        self._real[path] = result
        return result

    def nearest_existing(self, path: Path) -> Path:
        """Closest ancestor of ``path`` (itself included) that is an existing directory."""
        current = path
        while not self.isdir(current):
            if current.parent == current:
                break
            current = current.parent
        return current

    def missing_dirs(self, target_parent: Path) -> list[Path]:
        """Directories to create for ``target_parent``, shallowest first."""
        missing: list[Path] = []
        current = target_parent
        while not self.isdir(current) and current.parent != current:
            missing.append(current)
            current = current.parent
        missing.reverse()
        return missing


def _nearest_existing(path: Path) -> Path:
    return _Probe().nearest_existing(path)


def _missing_dirs(target_parent: Path) -> list[Path]:
    return _Probe().missing_dirs(target_parent)


def _op_type(source: Path, target: Path) -> OpType:
    return OpType.RENAME if source.parent == target.parent else OpType.MOVE


def _refresh_dirs(plan: OperationPlan, probe: _Probe | None = None,
                  cancel: Callable[[], bool] | None = None) -> None:
    probe = probe or _Probe()
    union: set[Path] = set()
    for op in plan.operations:
        _check(cancel)
        op.dirs_to_create = probe.missing_dirs(op.target.parent)
        union.update(op.dirs_to_create)
    plan.dirs_to_create = sorted(union, key=lambda p: (len(p.parts), str(p)))


# -- reasons ------------------------------------------------------------------------------------

def _reason(item: MediaItem, mode: Mode, target: Path, settings: Settings) -> str:
    if mode is Mode.ORGANIZE:
        for root_str in (settings.roots.movies, settings.roots.tv):
            if not root_str:
                continue
            root = Path(root_str)
            if target.is_relative_to(root):
                rel = target.parent.relative_to(root)
                where = f"{root.name}/{rel}" if str(rel) != "." else root.name
                return f"Organize: {item.media_type.value} → {where}"
        return f"Organize: {item.media_type.value} → {target.parent}"
    if mode is Mode.CLEAN:
        tags = _removed_tokens(item.source.name, target.name)
        return f"Clean: removed {', '.join(tags)}" if tags else "Clean: name normalised"
    rules = [t.rule for t in item.traces if t.before != t.after and t.rule not in _NON_RULES]
    return f"Rename: {', '.join(dict.fromkeys(rules)) or 'rules applied'}"


def _removed_tokens(old: str, new: str) -> list[str]:
    """Words of ``old`` that disappeared in ``new`` (cheap human-readable diff)."""
    kept = {w.casefold() for w in _WORDS.split(new) if w}
    return [w for w in _WORDS.split(old) if w and w.casefold() not in kept][:6]


# -- plan building ------------------------------------------------------------------------------

def _dest(item: MediaItem, mode: Mode) -> Path | None:
    """Final target path of a main item, or None when it has no proposal."""
    if mode is Mode.ORGANIZE:
        if item.target_path is None:
            return None
        return item.target_path.parent / item.final_name
    if item.proposed_name is None and item.user_name is None:
        return None
    return item.source.parent / item.final_name


def _make_op(item: MediaItem, target: Path, reason: str, selected: bool,
             depends_on: str | None = None) -> Operation:
    return Operation(
        source=item.source, target=target, op_type=_op_type(item.source, target),
        media_type=item.media_type, proposed_name=target.name, depends_on=depends_on,
        item_id=item.id, confidence=item.confidence, warnings=list(item.warnings),
        errors=list(item.errors), selected=selected, reason=reason,
    )


class _Forward:
    """Final location of a path once the folder operations (current, final) are done.

    The deepest folder operation containing the path wins (the first one added on a tie); the
    lookup walks the ancestors of the path instead of scanning every operation.
    """

    def __init__(self) -> None:
        self._final: dict[Path, Path] = {}

    def add(self, current: Path, final: Path) -> None:
        self._final.setdefault(current, final)

    def __call__(self, path: Path) -> Path:
        if not self._final:
            return path
        current = path
        while True:
            final = self._final.get(current)
            if final is not None:
                return final / path.relative_to(current)
            if current.parent == current:
                return path
            current = current.parent


def _plex_cleanup_dirs(plan: OperationPlan, dir_ops: list[Operation],
                       cancel: Callable[[], bool] | None = None) -> list[Path]:
    """Folders emptied by the plan (final paths, deepest first), to be removed when empty."""
    selected = plan.selected_ops()
    dir_sources = {op.source for op in dir_ops}
    is_dir_op = {id(op) for op in dir_ops}.__contains__  # identity: operations carry unique ids
    moved_files = {op.source for op in selected
                   if not is_dir_op(id(op)) and op.target.parent != op.source.parent}
    moved_dirs = {op.source for op in selected if is_dir_op(id(op)) and op.target.parent != op.source.parent}
    entered: set[Path] = set()  # folders (current tree) that receive something
    for op in selected:
        entered.update([op.target.parent, *op.target.parent.parents])
    forward = _Forward()
    for op in sorted((o for o in dir_ops if o.selected), key=lambda o: len(o.source.parts)):
        forward.add(op.source, forward(op.target.parent) / op.target.name)

    memo: dict[Path, bool] = {}

    def emptied(folder: Path) -> bool:
        if folder not in memo:
            _check(cancel)
            memo[folder] = False
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                return False
            result = folder not in entered
            for entry in entries:
                if not result:
                    break
                path = Path(entry.path)
                try:
                    entry_is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    entry_is_dir = False
                if entry_is_dir:
                    result = path in moved_dirs or emptied(path)
                else:
                    result = path in moved_files
            memo[folder] = result
        return memo[folder]

    found: set[Path] = set()
    for op in selected:
        _check(cancel)
        if not is_dir_op(id(op)) and op.source in moved_files and op.scope_root is not None:
            folder = op.source.parent
            while (folder != op.scope_root and folder.is_relative_to(op.scope_root)
                   and folder not in dir_sources and emptied(folder)):
                found.add(forward(folder))
                folder = folder.parent
    return sorted(found, key=lambda p: (-len(p.parts), str(p)))


def _collect_plex(items: list[MediaItem]) -> tuple[list[Operation], list[Operation]]:
    """PLEX mode: (file ops, folder ops deepest first) of ``items``, not validated."""
    by_id = {i.id: i for i in items}
    op_of: dict[str, Operation] = {}
    file_ops: list[Operation] = []
    dir_ops: list[Operation] = []
    linked = [i for i in items if i.parent_id in by_id and i.role in _SIDECAR_ROLES]
    linked_ids = {i.id for i in linked}
    for item in [i for i in items if i.id not in linked_ids] + linked:
        target = item.target_path
        if target is None or _nfc(str(target)) == _nfc(str(item.source)):
            continue
        kind = "folder" if item.is_dir else item.media_type.value
        parent_op = op_of.get(item.parent_id or "") if item.id in linked_ids else None
        op = _make_op(item, target, f"Plex: {kind}", item.included,
                      depends_on=parent_op.id if parent_op else None)
        op.scope_root = item.scope_root or item.source.parent
        if item.is_dir:
            dir_ops.append(op)
        else:
            file_ops.append(op)
        op_of[item.id] = op
        if parent_op is not None:
            parent_op.associated_op_ids.append(op.id)
    dir_ops.sort(key=lambda op: -len(op.source.parts))
    return file_ops, dir_ops


def _build_plex_plan(items: list[MediaItem], settings: Settings,
                     cancel: Callable[[], bool] | None = None,
                     listing: dict[Path, dict[str, str]] | None = None,
                     probe: _Probe | None = None) -> OperationPlan:
    """PLEX mode: one operation per item that has a target (files, then folders deepest first)."""
    plan = OperationPlan(Mode.PLEX)
    file_ops, dir_ops = _collect_plex(items)
    plan.operations = file_ops + dir_ops
    probe = probe or _Probe(listing)
    _refresh_dirs(plan, probe, cancel)
    plan.cleanup_dirs = _plex_cleanup_dirs(plan, dir_ops, cancel)
    revalidate(plan, settings, probe=probe, cancel=cancel)
    return plan


def _collect_ops(items: list[MediaItem], mode: Mode, settings: Settings
                 ) -> tuple[list[Operation], list[Operation]]:
    """(file ops, folder ops deepest first) of ``items``, not validated."""
    if mode is Mode.PLEX:
        return _collect_plex(items)
    by_id = {i.id: i for i in items}
    file_ops: list[Operation] = []
    dir_ops: list[Operation] = []
    for item in items:
        if item.parent_id in by_id and item.role in _SIDECAR_ROLES:
            continue  # linked sidecars are handled with their video
        dest = _dest(item, mode)
        parent_op: Operation | None = None
        if dest is not None and _nfc(str(dest)) != _nfc(str(item.source)):
            parent_op = _make_op(item, dest, _reason(item, mode, dest, settings), item.included)
        if item.is_dir:
            if parent_op is not None:
                dir_ops.append(parent_op)
            continue
        if parent_op is not None:
            file_ops.append(parent_op)
        for sid in item.linked_ids:
            sidecar = by_id.get(sid)
            if sidecar is None:
                continue
            sop = _sidecar_op(item, sidecar, dest, parent_op, mode)
            if sop is not None:
                file_ops.append(sop)
                if parent_op is not None:
                    parent_op.associated_op_ids.append(sop.id)
    dir_ops.sort(key=lambda op: -len(op.source.parts))
    return file_ops, dir_ops


def build_plan(items: list[MediaItem], mode: Mode, settings: Settings, *,
               cancel: Callable[[], bool] | None = None,
               listing: dict[Path, dict[str, str]] | None = None,
               probe: _Probe | None = None) -> OperationPlan:
    """Build and validate the plan for analysed ``items`` (files first, then folders).

    ``cancel`` is polled between operations; when it answers True, :class:`PlanCancelled` is raised.
    ``probe``: memo of disk answers shared with the caller (e.g. the executor of an Apply).
    """
    if mode is Mode.PLEX:
        return _build_plex_plan(items, settings, cancel, listing, probe)
    plan = OperationPlan(mode)
    file_ops, dir_ops = _collect_ops(items, mode, settings)
    plan.operations = file_ops + dir_ops
    probe = probe or _Probe()
    _refresh_dirs(plan, probe)
    revalidate(plan, settings, probe=probe)
    return plan


def build_group_plans(
    groups: dict[object, list[MediaItem]], clean_ops: list[Operation], mode: Mode, settings: Settings, *,
    cancel: Callable[[], bool] | None = None, listing: dict[Path, dict[str, str]] | None = None,
) -> dict[object, OperationPlan]:
    """One validated plan per group of items (the "dirty" origins of an incremental refresh).

    Disk probes (shared memo) only concern the operations of ``groups``; the collisions with
    ``clean_ops`` (operations of the groups that are reused) are checked in memory.
    """
    probe = _Probe(listing)
    plans: dict[object, OperationPlan] = {}
    for key, items in groups.items():
        _check(cancel)
        plan = OperationPlan(mode)
        file_ops, dir_ops = _collect_ops(items, mode, settings)
        plan.operations = file_ops + dir_ops
        _refresh_dirs(plan, probe, cancel)
        if mode is Mode.PLEX:
            plan.cleanup_dirs = _plex_cleanup_dirs(plan, dir_ops, cancel)
        plans[key] = plan
    for key, plan in plans.items():
        others = [*clean_ops]
        for other_key, other in plans.items():
            if other_key is not key:
                others.extend(other.operations)
        revalidate(plan, settings, probe=probe, cancel=cancel, extra_ops=others)
    return plans


_CONFLICT_RANK = {k: n for n, k in enumerate((
    ConflictKind.CHANGED_SINCE_PLAN, ConflictKind.SOURCE_MISSING, ConflictKind.TARGET_EXISTS,
    ConflictKind.DUPLICATE_TARGET, ConflictKind.PERMISSION, ConflictKind.OUTSIDE_ROOT,
    ConflictKind.INVALID_NAME, ConflictKind.NAME_TOO_LONG))}


def recheck_collisions(ops: list[Operation], everyone: list[Operation]) -> None:
    """Recompute, in memory only, the collisions of already validated ``ops`` with ``everyone``.

    Same rules as :func:`revalidate` for DUPLICATE_TARGET and "target is the source of another
    operation"; everything that needed the disk is kept from the previous validation.
    """
    sources = {_key(op.source): op for op in everyone if op.op_type is not OpType.DELETE}
    by_target: dict[str, list[Operation]] = {}
    for op in everyone:
        if op.op_type is not OpType.DELETE:
            by_target.setdefault(_key(op.target), []).append(op)
    for op in ops:
        if op.op_type is OpType.DELETE:
            continue
        # a disk TARGET_EXISTS (no other_op_id) or a case-only rename means the target exists
        exists = CASE_ONLY_WARNING in op.warnings or any(
            c.kind is ConflictKind.TARGET_EXISTS and c.other_op_id is None for c in op.conflicts)
        kept = [c for c in op.conflicts if c.kind is not ConflictKind.DUPLICATE_TARGET
                and not (c.kind is ConflictKind.TARGET_EXISTS and c.other_op_id is not None)]
        added: list[Conflict] = []
        target = op.target
        if not exists:
            other = sources.get(_key(target))
            if other is not None and other is not op:
                added.append(Conflict(
                    ConflictKind.TARGET_EXISTS, f"target is the source of another operation: {target}",
                    other_op_id=other.id))
        for other in by_target.get(_key(target), []):
            if other is not op:
                added.append(Conflict(
                    ConflictKind.DUPLICATE_TARGET, f"same target as another operation: {target}",
                    other_op_id=other.id))
        if added or len(kept) != len(op.conflicts):
            op.conflicts = sorted([*kept, *added], key=lambda c: _CONFLICT_RANK.get(c.kind, 99))
            if op.state in (OpState.PENDING, OpState.VALID, OpState.BLOCKED):
                op.state = OpState.BLOCKED if op.is_blocked else OpState.VALID


def protected_dirs_for(input_paths: list[Path], settings: Settings) -> list[Path]:
    """Folders never to remove: user-provided inputs plus the configured roots."""
    roots = settings.roots
    configured = [Path(r) for r in (roots.movies, roots.tv, roots.downloads, roots.staging) if r]
    return list(input_paths) + configured


def _sidecar_op(video: MediaItem, sidecar: MediaItem, video_dest: Path | None,
                parent_op: Operation | None, mode: Mode) -> Operation | None:
    if not sidecar_follows(video, sidecar, mode):
        return None
    if mode is Mode.ORGANIZE:
        if video_dest is None:
            return None  # video stays in place, so do its sidecars
        folder = video_dest.parent
    else:
        folder = sidecar.source.parent
    target = folder / sidecar_name_for(video.final_name, sidecar)
    if _nfc(str(target)) == _nfc(str(sidecar.source)):
        return None
    reason = (f"Follows {video.final_name}" if parent_op is not None
              else f"Sidecar renamed to match {video.final_name}")
    if parent_op is not None:
        op = _make_op(sidecar, target, reason, parent_op.selected, depends_on=parent_op.id)
    else:
        op = _make_op(sidecar, target, reason, sidecar.included)
    op.warnings = []  # a followed sidecar does not inherit the parsing warnings of its own name
    return op


# -- validation ---------------------------------------------------------------------------------


def _under(path: str, root: str) -> bool:
    return Path(path).is_relative_to(Path(root))


def _roots_real(roots: LibraryRoots) -> list[str]:
    return [os.path.realpath(r) for r in (roots.movies, roots.tv) if r]


def _revalidate_delete(op: Operation, plan: OperationPlan, probe: _Probe) -> None:
    """Checks of a permanent DELETE: existing regular file, writable folder, inside its scope."""
    op.conflicts = [c for c in op.conflicts if c.kind is ConflictKind.CHANGED_SINCE_PLAN]
    source = op.source
    if not probe.lexists(source):
        op.conflicts.append(Conflict(ConflictKind.SOURCE_MISSING, f"source no longer exists: {source}"))
    elif os.path.islink(source) or not os.path.isfile(source):
        op.errors = [e for e in op.errors if e != "not a regular file"] + ["not a regular file"]
    if not probe.writable(source.parent):
        op.conflicts.append(Conflict(ConflictKind.PERMISSION, "no write permission on the folder"))
    if op.scope_root is not None and not _under(
            probe.realpath(source), probe.realpath(op.scope_root)):
        op.conflicts.append(Conflict(ConflictKind.OUTSIDE_ROOT, "path is outside the cleaned folder"))
    if op.state in (OpState.PENDING, OpState.VALID, OpState.BLOCKED):
        op.state = OpState.BLOCKED if op.is_blocked else OpState.VALID


def revalidate(plan: OperationPlan, settings: Settings, *, roots: LibraryRoots | None = None,
               probe: _Probe | None = None, cancel: Callable[[], bool] | None = None,
               extra_ops: list[Operation] | None = None) -> None:
    """Recompute the conflicts of every operation (read-only filesystem checks).

    ``extra_ops``: operations of the same session that are not part of ``plan`` (the other origins of
    an incremental plan). They only take part in the collision checks (in memory), never validated.
    """
    probe = probe or _Probe()
    roots = roots or settings.roots
    real_roots = _roots_real(roots)
    ops = plan.operations
    everyone = ops if not extra_ops else [*ops, *extra_ops]
    sources = {_key(op.source): op for op in everyone if op.op_type is not OpType.DELETE}
    by_target: dict[str, list[Operation]] = {}
    for op in everyone:
        if op.op_type is OpType.DELETE:
            continue
        by_target.setdefault(_key(op.target), []).append(op)

    for op in ops:
        _check(cancel)
        if op.op_type is OpType.DELETE:
            _revalidate_delete(op, plan, probe)
            continue
        # CHANGED_SINCE_PLAN is decided outside the planner (undo plans): keep it
        op.conflicts = [c for c in op.conflicts if c.kind is ConflictKind.CHANGED_SINCE_PLAN]
        op.warnings = [w for w in op.warnings if w != CASE_ONLY_WARNING]
        source, target = op.source, op.target

        if not probe.lexists(source):
            op.conflicts.append(Conflict(ConflictKind.SOURCE_MISSING, f"source no longer exists: {source}"))

        if probe.lexists(target):
            if is_case_only(source, target):
                op.warnings.append(CASE_ONLY_WARNING)
            else:
                op.conflicts.append(Conflict(ConflictKind.TARGET_EXISTS, f"target already exists: {target}"))
        else:
            other = sources.get(_key(target))
            if other is not None and other is not op:
                op.conflicts.append(Conflict(
                    ConflictKind.TARGET_EXISTS, f"target is the source of another operation: {target}",
                    other_op_id=other.id))

        for other in by_target.get(_key(target), []):
            if other is not op:
                op.conflicts.append(Conflict(
                    ConflictKind.DUPLICATE_TARGET, f"same target as another operation: {target}",
                    other_op_id=other.id))

        if not probe.writable(source.parent) or not probe.writable(probe.nearest_existing(target.parent)):
            op.conflicts.append(Conflict(ConflictKind.PERMISSION, "no write permission on source or target folder"))

        if plan.mode is Mode.PLEX:
            if op.scope_root is not None and not _under(
                    probe.realpath(target), probe.realpath(op.scope_root)):
                op.conflicts.append(Conflict(
                    ConflictKind.OUTSIDE_ROOT, "target is outside the analysed folder"))
        elif plan.mode is Mode.CLEANUP:
            if op.scope_root is not None:
                scope = probe.realpath(op.scope_root)
                if not (_under(probe.realpath(source), scope) and _under(probe.realpath(target), scope)):
                    op.conflicts.append(Conflict(
                        ConflictKind.OUTSIDE_ROOT, "path is outside the cleaned folder"))
        elif plan.mode is Mode.ORGANIZE:
            anchor = probe.realpath(probe.nearest_existing(target.parent))
            if not any(_under(anchor, r) for r in real_roots):
                op.conflicts.append(Conflict(
                    ConflictKind.OUTSIDE_ROOT, "target is outside the configured library roots"))
        elif target.parent != source.parent:
            op.conflicts.append(Conflict(
                ConflictKind.OUTSIDE_ROOT, "target must stay in the source folder in this mode"))

        names = [target.name] + ([op.proposed_name] if op.proposed_name else [])
        if any(n in ("", ".", "..") or "/" in n or "\0" in n for n in names):
            op.conflicts.append(Conflict(ConflictKind.INVALID_NAME, f"invalid name: {target.name!r}"))
        if len(target.name.encode("utf-8")) > MAX_NAME_BYTES:
            op.conflicts.append(Conflict(
                ConflictKind.NAME_TOO_LONG, f"name exceeds {MAX_NAME_BYTES} bytes"))

        if op.state in (OpState.PENDING, OpState.VALID, OpState.BLOCKED):
            op.state = OpState.BLOCKED if op.is_blocked else OpState.VALID


# -- explicit resolutions -----------------------------------------------------------------------

_SUBTITLE_EXTS = frozenset("." + e.lower() for e in ExtensionSettings().subtitle)


def suggest_suffix_target(plan: OperationPlan, op: Operation) -> Path:
    """First `` (2)``, `` (3)``... variant of the target that is free on disk and in the plan."""
    taken = {_key(o.target) for o in plan.operations if o is not op}
    target = op.target
    suffix = target.suffix
    stem = target.stem
    info = None
    if suffix.lower() in _SUBTITLE_EXTS:
        stem, info = split_sidecar_suffix(stem)
    n = 2
    while True:
        name = format_sidecar_name(f"{stem} ({n})", info, suffix)
        candidate = target.with_name(name)
        if not os.path.lexists(candidate) and _key(candidate) not in taken:
            return candidate
        n += 1


def free_target(plan: OperationPlan, op: Operation, item: MediaItem) -> Path:
    """Free variant of the target Plex still understands: `` - 1080p`` / `` - Version 2`` for a video, a
    number before the ``-trailer`` suffix of an extra, else :func:`suggest_suffix_target`."""
    if item.role is not FileRole.VIDEO:
        return suggest_suffix_target(plan, op)
    taken = {_key(o.target) for o in plan.operations if o is not op}
    stem, suffix = op.target.stem, op.target.suffix
    numbers = itertools.count(2)
    if item.media_type is MediaType.EXTRA:
        inline = INLINE_EXTRA_RE.search(stem)
        tail = inline.group(0) if inline else ""
        names = (f"{stem.removesuffix(tail)} {n}{tail}" for n in numbers)
    else:
        resolution = item.release.resolution if item.release is not None else None
        labels = itertools.chain([resolution] if resolution else [], (f"Version {n}" for n in numbers))
        names = (f"{stem} - {label}" for label in labels)
    return next(c for c in (op.target.with_name(n + suffix) for n in names)
                if _key(c) not in taken and not os.path.lexists(c))


def suggest_version_target(op: Operation, item: MediaItem, *, settings: Settings | None = None) -> Path | None:
    """Target with `` - <resolution>`` appended to a movie's file name, or None if not applicable."""
    release = item.release
    if item.media_type is not MediaType.MOVIE or release is None or not release.resolution:
        return None
    settings = settings or Settings()
    folder = op.target.parent
    roots = LibraryRoots(movies=str(folder.parent))
    library = LibraryIndex.from_folder_names([folder.name], [])
    built = build_movie_target(release, op.target.suffix, roots=roots, library=library,
                               settings=settings, version=release.resolution)
    if built.error is not None or built.filename is None:
        return None
    return folder / built.filename


def set_op_target(plan: OperationPlan, op_id: str, new_target: Path, settings: Settings) -> None:
    """Change the target of one operation, refresh derived fields and revalidate the plan."""
    for op in plan.operations:
        if op.id == op_id:
            op.target = new_target
            op.proposed_name = new_target.name
            op.op_type = _op_type(op.source, new_target)
            _refresh_dirs(plan)
            revalidate(plan, settings)
            return
    raise KeyError(f"unknown operation id: {op_id}")
