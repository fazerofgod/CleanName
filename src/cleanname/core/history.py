"""Append-only execution journal (one JSONL file per batch) and undo-plan construction.

Every line is flushed and fsynced as soon as it is written, so a crash leaves a readable,
possibly truncated journal whose recorded operations can still be undone.
"""

from __future__ import annotations

import json
import logging
import os
import unicodedata
from bisect import bisect_left, bisect_right
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from cleanname.core.config import Settings, history_dir
from cleanname.core.fsops import is_case_only, stat_signature
from cleanname.core.planner import _refresh_dirs
from cleanname.core.models import (
    Conflict,
    ConflictKind,
    Mode,
    Operation,
    OperationPlan,
    OpState,
    OpType,
    to_jsonable,
)

log = logging.getLogger(__name__)

KIND_APPLY = "apply"
KIND_UNDO = "undo"
KIND_CLEANUP = "cleanup"
KIND_EMPTY_QUARANTINE = "empty_quarantine"
PERMANENT_DELETE_NOTE = "permanently deleted — cannot be restored"


@dataclass(slots=True)
class OpRecord:
    """One journaled operation."""

    op_id: str
    op_type: str
    source: Path
    target: Path
    method: str
    state: str
    message: str = ""
    signature: dict[str, int] | None = None
    is_dir: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class BatchSummary:
    id: str
    created_at: datetime
    kind: str
    mode: str
    undo_of: str | None
    counts: dict[str, int]
    complete: bool
    undone: bool
    path: Path


@dataclass(slots=True)
class BatchRecord:
    """Full content of one journal."""

    summary: BatchSummary
    header: dict[str, Any]
    ops: list[OpRecord] = field(default_factory=list)
    dirs_created: list[Path] = field(default_factory=list)
    dirs_removed: list[Path] = field(default_factory=list)
    footer: dict[str, Any] | None = None
    #: intent written before the main loop (absent from older journals)
    planned: list[OpRecord] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.summary.id

    @property
    def complete(self) -> bool:
        return self.footer is not None


class BatchJournal:
    """Writer of one batch journal; each ``record_*`` call is durable when it returns."""

    def __init__(self, path: Path, batch_id: str, fh: TextIO) -> None:
        self.path = path
        self.batch_id = batch_id
        self._fh: TextIO | None = fh
        self._counts = {"done": 0, "failed": 0, "skipped": 0}

    def _write(self, line: dict[str, Any]) -> None:
        if self._fh is None:
            raise ValueError("journal is closed")
        self._fh.write(json.dumps(to_jsonable(line), ensure_ascii=False) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def record_dirs_created(self, dirs: list[Path]) -> None:
        if dirs:
            self._write({"type": "dirs_created", "dirs": dirs})

    def record_planned(self, ops: list[dict[str, Any]]) -> None:
        """The operations about to run, in order, as ONE durable line."""
        if ops:
            self._write({"type": "planned", "ops": ops})

    def record_op(self, op: Operation, *, state: OpState, method: str = "", message: str = "",
                  signature: dict[str, int] | None = None, is_dir: bool = False) -> None:
        if state.value in self._counts:
            self._counts[state.value] += 1
        self._write({
            "type": "op", "op_id": op.id, "op_type": op.op_type, "source": op.source,
            "target": op.target, "method": method, "state": state, "message": message,
            "signature": signature, "is_dir": is_dir,
            **({"meta": op.meta} if op.meta else {}),
        })

    def record_dirs_removed(self, dirs: list[Path]) -> None:
        if dirs:
            self._write({"type": "dirs_removed", "dirs": dirs})

    def finish(self, *, cancelled: bool = False) -> None:
        """Write the footer and close the journal."""
        self._write({"type": "footer", "counts": dict(self._counts), "cancelled": cancelled})
        self.close()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def _parse_dt(text: str) -> datetime:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return datetime.fromtimestamp(0, timezone.utc)


def _op_record(row: dict[str, Any], state: str = "") -> OpRecord:
    return OpRecord(
        op_id=row.get("op_id", ""), op_type=row.get("op_type", ""),
        source=Path(row["source"]), target=Path(row["target"]),
        method=row.get("method", ""), state=row.get("state", state),
        message=row.get("message", ""), signature=row.get("signature"),
        is_dir=bool(row.get("is_dir", False)),
        meta=row.get("meta") if isinstance(row.get("meta"), dict) else {})


def _interrupted_op(record: BatchRecord, warnings: list[str]) -> OpRecord | None:
    """The one operation a crashed batch may have done without journaling it, when it was done.

    Every operation gets its ``op`` line before the next one starts, so only the first planned
    one without a line can be in that window.
    """
    if record.footer is not None:
        return None
    logged = {o.op_id for o in record.ops}
    op = next((p for p in record.planned if p.op_id not in logged), None)
    if op is None:
        return None
    source_there = os.path.lexists(op.source)
    if op.op_type == OpType.DELETE.value:
        if not source_there:
            warnings.append(f"{PERMANENT_DELETE_NOTE}: {op.source} (found after an interruption)")
        return None
    target_there = os.path.lexists(op.target)
    if source_there and target_there and is_case_only(op.source, op.target):
        # both spellings "exist" on a case-insensitive volume: the listing tells which one is real
        try:
            names = os.listdir(op.source.parent)
        except OSError as exc:
            warnings.append(f"cannot check the interrupted operation on {op.source}: {exc}")
            return None
        nfc = unicodedata.normalize
        source_there = op.source.name in names
        target_there = not source_there and nfc("NFC", op.target.name) in {nfc("NFC", n) for n in names}
    if not source_there and target_there:
        warnings.append(f"operation recovered after an interruption: {op.source} -> {op.target}")
        return replace(op, state=OpState.DONE.value)
    if source_there and target_there and not is_case_only(op.source, op.target):
        warnings.append(f"interrupted operation left both paths, nothing undone for it: "
                        f"{op.source} and {op.target}")
    elif not source_there:
        warnings.append(f"interrupted operation: neither {op.source} nor {op.target} exists")
    return None


def _follow(path: Path, renames: list[tuple[Path, Path]], by_source: dict[Path, list[int]], start: int) -> Path:
    """``path`` after ``renames[start:]``, each applied in turn to what the previous ones produced.

    ``by_source``: source -> its positions in ``renames``. Only ``path`` and its ancestors are looked
    up, so the cost does not grow with the number of renames.
    """
    while True:
        best: tuple[int, Path] | None = None
        for candidate in (path, *path.parents):
            positions = by_source.get(candidate)
            if positions:
                index = bisect_left(positions, start)
                if index < len(positions) and (best is None or positions[index] < best[0]):
                    best = (positions[index], candidate)
        if best is None:
            return path
        position, source = best
        path = renames[position][1] / path.relative_to(source)
        start = position + 1


MIN_BATCH_PREFIX = 6


class BatchIdError(ValueError):
    """A batch identifier that is empty, too short, unknown or ambiguous."""


class HistoryStore:
    """Directory of batch journals."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else history_dir()
        self._cache: dict[Path, tuple[tuple[int, int], BatchRecord]] = {}

    # -- writing ---------------------------------------------------------------------------

    def begin_batch(self, plan: OperationPlan, *, kind: str = KIND_APPLY,
                    undo_of: str | None = None) -> BatchJournal:
        """Create the journal file and write its header; raises OSError on failure."""
        self.root.mkdir(parents=True, exist_ok=True)
        batch_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc)
        path = self.root / f"{now.strftime('%Y%m%dT%H%M%SZ')}-{batch_id[:8]}.jsonl"
        fh = open(path, "x", encoding="utf-8")
        journal = BatchJournal(path, batch_id, fh)
        try:
            journal._write({
                "type": "header", "id": batch_id, "created_at": now, "kind": kind,
                "mode": plan.mode, "undo_of": undo_of, "plan_id": plan.id,
                "summary": plan.summary(),
            })
            dir_fd = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except BaseException:
            journal.close()
            raise
        return journal

    # -- reading ---------------------------------------------------------------------------

    def _files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted(self.root.glob("*.jsonl"))

    def _read(self, path: Path) -> BatchRecord | None:
        header: dict[str, Any] | None = None
        ops: list[OpRecord] = []
        planned: list[OpRecord] = []
        created: list[Path] = []
        removed: list[Path] = []
        footer: dict[str, Any] | None = None
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            log.warning("Cannot read journal %s: %s", path, exc)
            return None
        for raw in lines:
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                continue  # truncated or damaged line (normally the last one)
            kind = row.get("type")
            if kind == "header":
                header = row
            elif kind == "op":
                ops.append(_op_record(row))
            elif kind == "planned":
                planned.extend(_op_record(r, "planned") for r in row.get("ops", []))
            elif kind == "dirs_created":
                created.extend(Path(d) for d in row.get("dirs", []))
            elif kind == "dirs_removed":
                removed.extend(Path(d) for d in row.get("dirs", []))
            elif kind == "footer":
                footer = row
        if header is None:
            return None
        counts = (footer or {}).get("counts") or {
            s: sum(1 for o in ops if o.state == s) for s in ("done", "failed", "skipped")}
        summary = BatchSummary(
            id=header["id"], created_at=_parse_dt(header.get("created_at", "")),
            kind=header.get("kind", KIND_APPLY), mode=header.get("mode", ""),
            undo_of=header.get("undo_of"), counts=dict(counts), complete=footer is not None,
            undone=False, path=path)
        return BatchRecord(summary, header, ops, created, removed, footer, planned)

    def _read_cached(self) -> list[BatchRecord]:
        """Every readable journal; a file whose mtime and size are unchanged is not parsed again."""
        fresh: dict[Path, tuple[tuple[int, int], BatchRecord]] = {}
        records: list[BatchRecord] = []
        for path in self._files():
            try:
                st = path.stat()
                key = (st.st_mtime_ns, st.st_size)
            except OSError:
                key = None  # _read logs the problem
            hit = self._cache.get(path)
            record = hit[1] if hit is not None and hit[0] == key else self._read(path)
            if record is None:
                continue
            if key is not None:
                fresh[path] = (key, record)
            # own summary: ``undone`` is set per call and must not change one already handed out
            records.append(replace(record, summary=replace(record.summary)))
        self._cache = fresh
        return records

    def _records(self) -> list[BatchRecord]:
        records = self._read_cached()
        undone: set[str] = set()
        for rec in records:
            s = rec.summary
            if (s.kind == KIND_UNDO and s.undo_of and rec.footer is not None
                    and not rec.footer.get("cancelled") and s.counts.get("done", 0) > 0
                    and s.counts.get("failed", 0) == 0 and s.counts.get("skipped", 0) == 0):
                undone.add(s.undo_of)
        for rec in records:
            rec.summary.undone = rec.summary.id in undone
        records.sort(key=lambda r: (r.summary.created_at, r.summary.path.name), reverse=True)
        return records

    def records(self) -> list[BatchRecord]:
        """All batches with their operations, most recent first (read once for many look-ups)."""
        return self._records()

    def list_batches(self) -> list[BatchSummary]:
        """All batches, most recent first."""
        return [r.summary for r in self._records()]

    def load_batch(self, batch_id: str) -> BatchRecord:
        for rec in self._records():
            if rec.summary.id == batch_id:
                return rec
        raise KeyError(f"unknown batch id: {batch_id}")

    def resolve_batch(self, ident: str) -> BatchSummary:
        """Batch for a full id or a unique prefix of at least 6 characters (never guesses)."""
        ident = (ident or "").strip()
        if not ident:
            raise BatchIdError("batch id is empty")
        batches = self.list_batches()
        exact = [b for b in batches if b.id == ident]
        if exact:
            return exact[0]
        if len(ident) < MIN_BATCH_PREFIX:
            raise BatchIdError(
                f"batch id {ident!r} is too short (at least {MIN_BATCH_PREFIX} characters)")
        matches = [b for b in batches if b.id.startswith(ident)]
        if not matches:
            raise BatchIdError(f"unknown batch id: {ident}")
        if len(matches) > 1:
            raise BatchIdError(f"ambiguous batch id: {ident} matches {len(matches)} batches")
        return matches[0]

    def is_undone(self, batch_id: str) -> bool:
        return self.load_batch(batch_id).summary.undone

    # -- undo ------------------------------------------------------------------------------

    def build_undo_plan(self, batch_id: str, settings: Settings) -> OperationPlan:
        """Plan that reverses the DONE operations of a batch.

        Files are restored in reverse order, then renamed folders in their original order
        (deepest first). Every path is expressed in the *current* state of the disk, so the
        whole plan can be validated up front. ``settings`` gives the quarantine folder name.
        """
        record = self.load_batch(batch_id)
        all_done = [o for o in record.ops if o.state == OpState.DONE.value]
        notes: list[str] = []
        recovered = _interrupted_op(record, notes)
        if recovered is not None:
            all_done.append(recovered)
        done = [o for o in all_done if o.op_type != OpType.DELETE.value]
        # what an earlier, cancelled or partial, undo of this batch already put back
        restored = {(o.source, o.target) for r in self._records()
                    if r.summary.kind == KIND_UNDO and r.summary.undo_of == batch_id
                    for o in (*r.ops, _interrupted_op(r, [])) if o and o.state == OpState.DONE.value}
        try:
            mode = Mode(record.summary.mode)
        except ValueError:
            mode = Mode.CLEAN
        plan = OperationPlan(mode)
        plan.warnings.extend(notes)
        for gone in all_done:
            if gone.op_type == OpType.DELETE.value:
                plan.warnings.append(f"{PERMANENT_DELETE_NOTE}: {gone.source}")
        dir_ops = [(i, o) for i, o in enumerate(done) if o.is_dir]

        renames = [(o.source, o.target) for _i, o in dir_ops]
        positions = [i for i, _o in dir_ops]
        by_source: dict[Path, list[int]] = {}
        for position, (source, _target) in enumerate(renames):
            by_source.setdefault(source, []).append(position)

        ordered = ([(i, o) for i, o in reversed(list(enumerate(done))) if not o.is_dir]
                   + [(i, o) for i, o in dir_ops])
        for index, rec in ordered:
            later = bisect_right(positions, index)  # the folder renames made after this operation
            current = _follow(rec.target, renames, by_source, later)
            origin = _follow(rec.source, renames, by_source, later)
            if (current, origin) in restored:
                continue
            op = Operation(
                source=current, target=origin,
                op_type=OpType.RENAME if current.parent == origin.parent else OpType.MOVE,
                proposed_name=origin.name, reason=f"Undo of batch {record.summary.id[:8]}")
            if not os.path.lexists(current):
                op.conflicts.append(Conflict(
                    ConflictKind.CHANGED_SINCE_PLAN, f"file no longer at {current}"))
            elif rec.signature and not rec.is_dir:
                try:
                    changed = stat_signature(current) != rec.signature
                except OSError:
                    changed = True
                if changed:
                    op.conflicts.append(Conflict(
                        ConflictKind.CHANGED_SINCE_PLAN, f"file modified since the batch: {current}"))
            if os.path.lexists(origin) and not is_case_only(current, origin):
                op.conflicts.append(Conflict(
                    ConflictKind.TARGET_EXISTS, f"original path is occupied: {origin}"))
            op.state = OpState.BLOCKED if op.is_blocked else OpState.VALID
            plan.operations.append(op)
        _refresh_dirs(plan)
        cleanup = set(record.dirs_created)
        if record.summary.kind == KIND_CLEANUP:  # tidy a quarantine folder left empty by this restore
            qname = settings.cleanup.quarantine_dir_name
            cleanup.update(q for o in done for q in o.target.parents if q.name == qname)
        plan.cleanup_dirs = sorted(cleanup, key=lambda p: (-len(p.parts), str(p)))
        return plan
