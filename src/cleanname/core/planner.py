"""Read-only planner: turns analysed items into an OperationPlan and validates it.

Nothing here writes to disk. Resolutions (suffix, version, manual target) only run on explicit call.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from cleanname.core.analysis import sidecar_follows, sidecar_name_for
from cleanname.core.associations import split_sidecar_suffix
from cleanname.core.config import LibraryRoots, ExtensionSettings, Settings
from cleanname.core.formatting import format_sidecar_name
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
from cleanname.core.plex import build_movie_target

_SIDECAR_ROLES = (FileRole.SUBTITLE, FileRole.METADATA, FileRole.IMAGE)
CASE_ONLY_WARNING = "case-only rename"
MAX_NAME_BYTES = 255
_WORDS = re.compile(r"[\s._\-\[\]()]+")
_NON_RULES = frozenset({"associate", "sanitize", "empty-guard"})


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _key(path: Path) -> str:
    return _nfc(str(path)).casefold()


def _nearest_existing(path: Path) -> Path:
    """Closest ancestor of ``path`` (itself included) that is an existing directory."""
    current = path
    while not os.path.isdir(current):
        if current.parent == current:
            break
        current = current.parent
    return current


def _missing_dirs(target_parent: Path) -> list[Path]:
    """Directories to create for ``target_parent``, shallowest first."""
    missing: list[Path] = []
    current = target_parent
    while not os.path.isdir(current) and current.parent != current:
        missing.append(current)
        current = current.parent
    missing.reverse()
    return missing


def _op_type(source: Path, target: Path) -> OpType:
    return OpType.RENAME if source.parent == target.parent else OpType.MOVE


def _refresh_dirs(plan: OperationPlan) -> None:
    union: set[Path] = set()
    for op in plan.operations:
        op.dirs_to_create = _missing_dirs(op.target.parent)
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


def _forward(pairs: list[tuple[Path, Path]], path: Path) -> Path:
    """Final location of ``path`` once the folder operations ``pairs`` (current, final) are done."""
    best: tuple[Path, Path] | None = None
    for current, final in pairs:
        if path == current or path.is_relative_to(current):
            if best is None or len(current.parts) > len(best[0].parts):
                best = (current, final)
    return path if best is None else best[1] / path.relative_to(best[0])


def _plex_cleanup_dirs(plan: OperationPlan, dir_ops: list[Operation]) -> list[Path]:
    """Folders emptied by the plan (final paths, deepest first), to be removed when empty."""
    selected = plan.selected_ops()
    dir_sources = {op.source for op in dir_ops}
    moved_files = {op.source for op in selected
                   if op not in dir_ops and op.target.parent != op.source.parent}
    moved_dirs = {op.source for op in selected if op in dir_ops and op.target.parent != op.source.parent}
    entered: set[Path] = set()  # folders (current tree) that receive something
    for op in selected:
        entered.update([op.target.parent, *op.target.parent.parents])
    pairs: list[tuple[Path, Path]] = []
    for op in sorted((o for o in dir_ops if o.selected), key=lambda o: len(o.source.parts)):
        pairs.append((op.source, _forward(pairs, op.target.parent) / op.target.name))

    memo: dict[Path, bool] = {}

    def emptied(folder: Path) -> bool:
        if folder not in memo:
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
                if entry.is_dir(follow_symlinks=False):
                    result = path in moved_dirs or emptied(path)
                else:
                    result = path in moved_files
            memo[folder] = result
        return memo[folder]

    found: set[Path] = set()
    for op in selected:
        if op not in dir_ops and op.source in moved_files and op.scope_root is not None:
            folder = op.source.parent
            while (folder != op.scope_root and folder.is_relative_to(op.scope_root)
                   and folder not in dir_sources and emptied(folder)):
                found.add(_forward(pairs, folder))
                folder = folder.parent
    return sorted(found, key=lambda p: (-len(p.parts), str(p)))


def _build_plex_plan(items: list[MediaItem], settings: Settings) -> OperationPlan:
    """PLEX mode: one operation per item that has a target (files, then folders deepest first)."""
    by_id = {i.id: i for i in items}
    plan = OperationPlan(Mode.PLEX)
    op_of: dict[str, Operation] = {}
    file_ops: list[Operation] = []
    dir_ops: list[Operation] = []
    linked = [i for i in items if i.parent_id in by_id and i.role in _SIDECAR_ROLES]
    for item in [i for i in items if i not in linked] + linked:
        target = item.target_path
        if target is None or _nfc(str(target)) == _nfc(str(item.source)):
            continue
        kind = "folder" if item.is_dir else item.media_type.value
        parent_op = op_of.get(item.parent_id or "") if item in linked else None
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
    plan.operations = file_ops + dir_ops
    _refresh_dirs(plan)
    plan.cleanup_dirs = _plex_cleanup_dirs(plan, dir_ops)
    revalidate(plan, settings)
    return plan


def build_plan(items: list[MediaItem], mode: Mode, settings: Settings) -> OperationPlan:
    """Build and validate the plan for analysed ``items`` (files first, then folders)."""
    if mode is Mode.PLEX:
        return _build_plex_plan(items, settings)
    by_id = {i.id: i for i in items}
    plan = OperationPlan(mode)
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
    plan.operations = file_ops + dir_ops
    _refresh_dirs(plan)
    revalidate(plan, settings)
    return plan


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

def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _is_case_only(source: Path, target: Path) -> bool:
    """Same folder, names equal ignoring case, and both paths are the very same file."""
    return (source.parent == target.parent and source.name != target.name
            and _nfc(source.name).casefold() == _nfc(target.name).casefold()
            and _same_file(source, target))


def _under(path: str, root: str) -> bool:
    return Path(path).is_relative_to(Path(root))


def _writable(path: Path) -> bool:
    return os.access(path, os.W_OK)


def _roots_real(roots: LibraryRoots) -> list[str]:
    return [os.path.realpath(r) for r in (roots.movies, roots.tv) if r]


def _revalidate_delete(op: Operation, plan: OperationPlan) -> None:
    """Checks of a permanent DELETE: existing regular file, writable folder, inside its scope."""
    op.conflicts = [c for c in op.conflicts if c.kind is ConflictKind.CHANGED_SINCE_PLAN]
    source = op.source
    if not os.path.lexists(source):
        op.conflicts.append(Conflict(ConflictKind.SOURCE_MISSING, f"source no longer exists: {source}"))
    elif os.path.islink(source) or not os.path.isfile(source):
        op.errors = [e for e in op.errors if e != "not a regular file"] + ["not a regular file"]
    if not _writable(source.parent):
        op.conflicts.append(Conflict(ConflictKind.PERMISSION, "no write permission on the folder"))
    if op.scope_root is not None and not _under(
            os.path.realpath(source), os.path.realpath(op.scope_root)):
        op.conflicts.append(Conflict(ConflictKind.OUTSIDE_ROOT, "path is outside the cleaned folder"))
    if op.state in (OpState.PENDING, OpState.VALID, OpState.BLOCKED):
        op.state = OpState.BLOCKED if op.is_blocked else OpState.VALID


def revalidate(plan: OperationPlan, settings: Settings, *, roots: LibraryRoots | None = None) -> None:
    """Recompute the conflicts of every operation (read-only filesystem checks)."""
    roots = roots or settings.roots
    real_roots = _roots_real(roots)
    ops = plan.operations
    sources = {_key(op.source): op for op in ops if op.op_type is not OpType.DELETE}
    by_target: dict[str, list[Operation]] = {}
    for op in ops:
        if op.op_type is OpType.DELETE:
            continue
        by_target.setdefault(_key(op.target), []).append(op)

    for op in ops:
        if op.op_type is OpType.DELETE:
            _revalidate_delete(op, plan)
            continue
        # CHANGED_SINCE_PLAN is decided outside the planner (undo plans): keep it
        op.conflicts = [c for c in op.conflicts if c.kind is ConflictKind.CHANGED_SINCE_PLAN]
        op.warnings = [w for w in op.warnings if w != CASE_ONLY_WARNING]
        source, target = op.source, op.target

        if not os.path.lexists(source):
            op.conflicts.append(Conflict(ConflictKind.SOURCE_MISSING, f"source no longer exists: {source}"))

        if os.path.lexists(target):
            if _is_case_only(source, target):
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

        if not _writable(source.parent) or not _writable(_nearest_existing(target.parent)):
            op.conflicts.append(Conflict(ConflictKind.PERMISSION, "no write permission on source or target folder"))

        if plan.mode is Mode.PLEX:
            if op.scope_root is not None and not _under(
                    os.path.realpath(target), os.path.realpath(op.scope_root)):
                op.conflicts.append(Conflict(
                    ConflictKind.OUTSIDE_ROOT, "target is outside the analysed folder"))
        elif plan.mode is Mode.CLEANUP:
            if op.scope_root is not None:
                scope = os.path.realpath(op.scope_root)
                if not (_under(os.path.realpath(source), scope) and _under(os.path.realpath(target), scope)):
                    op.conflicts.append(Conflict(
                        ConflictKind.OUTSIDE_ROOT, "path is outside the cleaned folder"))
        elif plan.mode is Mode.ORGANIZE:
            anchor = os.path.realpath(_nearest_existing(target.parent))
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
