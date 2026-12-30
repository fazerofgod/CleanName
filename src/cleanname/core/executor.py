"""Safe execution of an OperationPlan: preflight, journaled apply, cancellation.

Invariants: nothing is ever overwritten, a source is deleted only after a verified copy,
only planned targets (and their missing parent folders) are written, failures are reported
per operation, and every executed operation is journaled.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - not on macOS
    fcntl = None  # type: ignore[assignment]

from cleanname.core import fsops
from cleanname.core.config import Settings, app_support_dir
from cleanname.core.history import KIND_APPLY, KIND_UNDO, PERMANENT_DELETE_NOTE, HistoryStore
from cleanname.core.models import ConflictKind, Operation, OperationPlan, OpState, OpType
from cleanname.core.planner import _nearest_existing, _Probe, revalidate

CANCELLED = "cancelled"
PARENT_FAILED = "parent operation did not complete"
#: longest wait for another process (or thread) to finish moving files
LOCK_TIMEOUT = 10.0
LOCK_BUSY = "another CleanName is moving files; try again in a moment"

log = logging.getLogger(__name__)


@dataclass(slots=True)
class PreflightReport:
    blocking: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class OpResult:
    op_id: str
    state: OpState
    message: str
    source: Path
    target: Path
    method: str = ""


@dataclass(slots=True)
class ExecutionReport:
    batch_id: str
    kind: str
    started_at: datetime
    finished_at: datetime | None = None
    results: list[OpResult] = field(default_factory=list)
    created_dirs: list[Path] = field(default_factory=list)
    removed_dirs: list[Path] = field(default_factory=list)
    cancelled: bool = False
    warnings: list[str] = field(default_factory=list)
    #: items left out before the run because their file changed on disk or their volume is offline
    #: (source path -> message)
    preflight_skipped: dict[str, str] = field(default_factory=dict)

    def summary(self) -> dict[str, int]:
        count = lambda s: sum(1 for r in self.results if r.state is s)  # noqa: E731
        return {
            "done": count(OpState.DONE), "failed": count(OpState.FAILED),
            "skipped": count(OpState.SKIPPED), "created_dirs": len(self.created_dirs),
            "removed_dirs": len(self.removed_dirs), "cancelled": int(self.cancelled),
        }


def _is_dir(path: Path) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def _device(path: Path) -> int:
    return os.stat(path).st_dev


def _block_message(op: Operation) -> str:
    parts = list(op.errors) + [c.message for c in op.conflicts if c.blocking]
    return "; ".join(parts) or "blocked"


def preflight(plan: OperationPlan, settings: Settings, *, kind: str = KIND_APPLY,
              probe: _Probe | None = None, validated: bool = False) -> PreflightReport:
    """Read-only checks before executing ``plan``: revalidation, cross-volume copies, free space.

    Undo plans (``kind="undo"``) restore files outside the library roots, so the
    OUTSIDE_ROOT check is not applied to them.
    """
    if not validated:  # a plan just built with the same probe is already validated
        revalidate(plan, settings, probe=probe)
    report = PreflightReport()
    if kind == KIND_UNDO:
        for op in plan.operations:
            op.conflicts = [c for c in op.conflicts if c.kind is not ConflictKind.OUTSIDE_ROOT]
            if op.state in (OpState.PENDING, OpState.VALID, OpState.BLOCKED):
                op.state = OpState.BLOCKED if op.is_blocked else OpState.VALID
    blocked: dict[str, str] = {}
    for op in plan.selected_ops():
        if op.is_blocked:
            blocked[op.id] = _block_message(op)
    copies: dict[int, list[tuple[Operation, int]]] = {}
    for op in plan.selected_ops():
        if op.id in blocked or op.op_type is OpType.DELETE:
            continue
        try:
            src_stat = os.lstat(op.source)
            anchor = _nearest_existing(op.target.parent)
            dst_dev = _device(anchor)
        except OSError:
            continue
        if src_stat.st_dev == dst_dev:
            continue
        if _is_dir(op.source):
            blocked[op.id] = "moving a folder across volumes is not supported"
            continue
        report.warnings.append(
            f"{op.source.name}: copied across volumes ({src_stat.st_size} bytes), not renamed")
        copies.setdefault(dst_dev, []).append((op, src_stat.st_size))
    for dev, entries in copies.items():
        total = sum(size for _, size in entries)
        anchor = _nearest_existing(entries[0][0].target.parent)
        try:
            free = shutil.disk_usage(anchor).free
        except OSError:
            continue
        if free < total + fsops.FREE_SPACE_MARGIN:
            for op, _ in entries:
                blocked[op.id] = (f"not enough free space on destination volume "
                                  f"({free} free, {total} needed)")
    report.blocking = list(blocked.items())
    return report


def _delete_file(path: Path) -> str:
    """Permanently unlink a regular file (never a folder or a symlink); return the method name."""
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EPERM, "refusing to delete: not a regular file", str(path))
    os.unlink(path)
    return "delete"


def _cancelled(cancel: threading.Event | None) -> bool:
    return cancel is not None and cancel.is_set()


def _real(path: Path | str) -> str:
    return os.path.realpath(path)


def _never_removable(settings: Settings) -> set[str]:
    """Real paths of folders that are never removed, whatever the plan says."""
    home = Path.home()
    fixed = [home, home / "Downloads", home / "Desktop", home / "Documents", Path("/")]
    roots = settings.roots
    configured = [Path(r) for r in (roots.movies, roots.tv, roots.downloads, roots.staging) if r]
    return {_real(p) for p in fixed + configured}


def _is_volume_root(real: str) -> bool:
    parts = Path(real).parts
    return len(parts) == 3 and parts[1] == "Volumes"


def is_protected_dir(path: Path, plan: OperationPlan, settings: Settings,
                     _memo: dict | None = None) -> bool:
    """True when ``path`` must never be removed (protected dir or ancestor, root, home...).

    ``_memo``: real paths of the protected folders, computed once per execution by the caller.
    """
    real = _real(path)
    if _memo is None:
        _memo = {}
    if "never" not in _memo:
        _memo["never"] = _never_removable(settings)
        _memo["protected"] = [_real(p) for p in plan.protected_dirs]
    if real in _memo["never"] or _is_volume_root(real):
        return True
    prefix = real.rstrip(os.sep) + os.sep
    for p_real in _memo["protected"]:
        if p_real == real or (p_real + os.sep).startswith(prefix):
            return True
    return False


def _rmdir_if_empty(path: Path, report: ExecutionReport, plan: OperationPlan,
                    settings: Settings, memo: dict | None = None) -> bool:
    """Remove ``path`` when it is an empty, unprotected directory; True when removed."""
    try:
        if is_protected_dir(path, plan, settings, memo):
            return False
        if not _is_dir(path):
            return False
        if os.listdir(path):
            report.warnings.append(f"folder not empty, kept: {path}")
            return False
        os.rmdir(path)
        return True
    except OSError as exc:
        report.warnings.append(f"cannot remove folder {path}: {exc}")
        return False


@contextmanager
def _apply_lock(cancel: threading.Event | None) -> Iterator[None]:
    """Exclusive inter-process lock held while files move; OSError when it stays taken."""
    if fcntl is None:
        log.warning("File locking unavailable; running without the apply lock")
        yield
        return
    path = app_support_dir() / "apply.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:  # closing the file releases the lock
        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if _cancelled(cancel) or time.monotonic() >= deadline:
                    raise OSError(LOCK_BUSY) from None
                time.sleep(0.1)
            except OSError as exc:
                if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
                    raise
                log.warning("Cannot lock %s (%s); running without the apply lock", path, exc)
                break
        yield


def execute(
    plan: OperationPlan, settings: Settings, *, history: HistoryStore,
    kind: str = KIND_APPLY, undo_of: str | None = None,
    progress: Callable[[int, int, Operation], None] | None = None,
    cancel: threading.Event | None = None,
    probe: _Probe | None = None, validated: bool = False,
    refuse: Callable[[Operation], str] | None = None,
) -> ExecutionReport:
    """Execute the selected operations of ``plan``; ``op.state`` is updated in place.

    ``validated``: ``plan`` was just built with ``probe`` (shared with the caller's checks): it is
    not revalidated.

    ``refuse``: asked right before each operation; a reason (not "") skips it.

    One execution at a time across processes: raises OSError, before touching anything, when
    another one does not finish within :data:`LOCK_TIMEOUT`.
    """
    with _apply_lock(cancel):
        return _execute(plan, settings, history=history, kind=kind, undo_of=undo_of,
                        progress=progress, cancel=cancel, probe=probe, validated=validated, refuse=refuse)


def _execute(
    plan: OperationPlan, settings: Settings, *, history: HistoryStore, kind: str,
    undo_of: str | None, progress: Callable[[int, int, Operation], None] | None,
    cancel: threading.Event | None, probe: _Probe | None, validated: bool,
    refuse: Callable[[Operation], str] | None,
) -> ExecutionReport:
    pre = preflight(plan, settings, kind=kind, probe=probe, validated=validated)
    protect_memo: dict = {}
    made_dirs: set[Path] = set()
    blocked = dict(pre.blocking)
    # the journal is opened before any change: failure here raises and nothing is touched
    journal = history.begin_batch(plan, kind=kind, undo_of=undo_of)
    report = ExecutionReport(journal.batch_id, kind, datetime.now(timezone.utc),
                             warnings=[*plan.warnings, *pre.warnings])
    by_id = {op.id: op for op in plan.operations}
    selected = plan.selected_ops()
    total = len(selected)
    verify = settings.execution.verify
    try:
        # c) folders needed by the executable operations, journaled as soon as created
        mkdir_errors: dict[str, str] = {}
        created: list[Path] = []
        for op in selected:
            if op.id in blocked or _cancelled(cancel) or op.op_type is OpType.DELETE:
                continue
            try:
                fsops.make_dirs(op.target.parent, on_create=created.append, known=made_dirs)
            except OSError as exc:
                mkdir_errors[op.id] = f"cannot create target folder: {exc}"
        journal.record_dirs_created(created)
        report.created_dirs = list(created)
        journal.record_planned([
            {"op_id": op.id, "op_type": op.op_type, "source": op.source, "target": op.target,
             "is_dir": _is_dir(op.source), **({"meta": op.meta} if op.meta else {})}
            for op in selected if op.id not in blocked])

        # d) main loop, in plan order
        stop = False
        for pos, op in enumerate(selected, start=1):
            state, method, message = OpState.SKIPPED, "", ""
            is_dir = False
            signature: dict[str, int] | None = None
            parent = by_id.get(op.depends_on) if op.depends_on else None
            if op.id in blocked:
                message = blocked[op.id]
            elif stop or _cancelled(cancel):
                stop, message = True, CANCELLED
            elif parent is not None and parent.state is not OpState.DONE:
                message = PARENT_FAILED
            elif op.id in mkdir_errors:
                state, message = OpState.FAILED, mkdir_errors[op.id]
            elif refuse is not None and (reason := refuse(op)):
                message = reason
            else:
                try:
                    if op.op_type is OpType.DELETE:
                        method = _delete_file(op.source)
                        message = PERMANENT_DELETE_NOTE
                        op.state = state = OpState.DONE
                        journal.record_op(op, state=state, method=method, message=message)
                        report.results.append(OpResult(op.id, state, message, op.source, op.target, method))
                        if progress is not None:
                            progress(pos, total, op)
                        continue
                    is_dir = _is_dir(op.source)
                    # no lexists() pre-checks: the atomic rename (RENAME_EXCL) answers EEXIST / ENOENT itself
                    try:
                        if is_dir:
                            fsops.rename_no_replace(op.source, op.target)
                            method = "rename"
                        else:
                            method = fsops.move_path(op.source, op.target, verify=verify, cancel=cancel)
                    except FileExistsError:
                        raise FileExistsError(errno.EEXIST, "target already exists", str(op.target)) from None
                    except FileNotFoundError:
                        raise FileNotFoundError(errno.ENOENT, "source no longer exists", str(op.source)) from None
                    state = OpState.DONE
                    if not is_dir:
                        try:
                            signature = fsops.stat_signature(op.target)
                        except OSError:
                            signature = None
                except fsops.OperationCancelled:
                    stop, message, method = True, CANCELLED, ""
                except Exception as exc:  # noqa: BLE001 - reported per operation
                    state = OpState.FAILED
                    message = f"{type(exc).__name__}: {exc}"
            op.state = state
            journal.record_op(op, state=state, method=method, message=message,
                              signature=signature, is_dir=is_dir)
            report.results.append(OpResult(op.id, state, message, op.source, op.target, method))
            if progress is not None:
                progress(pos, total, op)
        # an undo stopped after its last operation is complete: the batch must count as undone
        report.cancelled = stop or (kind != KIND_UNDO and _cancelled(cancel))

        # e) source folders emptied by moves (apply only)
        removed: list[Path] = []
        if settings.execution.remove_empty_source_dirs and kind == KIND_APPLY:
            sources = {op.source.parent for op in selected
                       if op.state is OpState.DONE and op.op_type is OpType.MOVE}
            for folder in sorted(sources, key=lambda p: (-len(p.parts), str(p))):
                if _rmdir_if_empty(folder, report, plan, settings, protect_memo):
                    removed.append(folder)
            journal.record_dirs_removed(removed)
        # f) folders to clean up (undo of created folders)
        cleaned: list[Path] = []
        for folder in plan.cleanup_dirs:
            if _rmdir_if_empty(folder, report, plan, settings, protect_memo):
                cleaned.append(folder)
        journal.record_dirs_removed(cleaned)
        report.removed_dirs = removed + cleaned

        # g) footer
        journal.finish(cancelled=report.cancelled)
    finally:
        journal.close()
    report.finished_at = datetime.now(timezone.utc)
    return report
