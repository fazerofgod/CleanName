"""Command line: ``plan`` (read-only), ``apply`` (plan, confirm, execute), ``undo`` (any apply or
cleanup batch), ``clean`` (junk-file cleanup, dry run by default), ``restore`` (undo a cleanup batch)
``history`` and ``watch`` (watched folders)."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from pathlib import Path

from cleanname.core import watch
from cleanname.core.cleanup import (
    CleanupCandidate,
    CleanupError,
    CleanupReport,
    detect,
    execute_cleanup,
    run_auto_cleanup,
    select_candidates,
)
from cleanname.core.config import Settings, load_settings, settings_path
from cleanname.core.executor import ExecutionReport, execute
from cleanname.core.history import (
    KIND_CLEANUP,
    KIND_EMPTY_QUARANTINE,
    KIND_UNDO,
    BatchIdError,
    HistoryStore,
)
from cleanname.core.models import Mode, Operation, OperationPlan, to_jsonable
from cleanname.core.naming_format import PRESET_ALIASES, PRESETS, apply_preset
from cleanname.core.pipeline import hold_review, make_plan
from cleanname.core.rename_rules import Rule, rules_from_dicts

log = logging.getLogger("cleanname.cli")
_MODES = {"clean": Mode.CLEAN, "rename": Mode.RENAME, "organize": Mode.ORGANIZE, "plex": Mode.PLEX}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cleanname-cli", description="CleanName: rename and organize media files.")
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("paths", nargs="+", type=Path)
    common.add_argument("--mode", choices=sorted(_MODES), default=None)
    common.add_argument("--json", action="store_true", dest="as_json")
    common.add_argument("--movies-root", type=Path)
    common.add_argument("--tv-root", type=Path)
    common.add_argument("--depth", type=int)
    common.add_argument("--rules", type=Path, help="JSON file with rename rules")
    common.add_argument("--collections", choices=("off", "sequels", "distributor"),
                        help="group movies in '… Collection' folders (this run only)")
    common.add_argument("--collection-sort", choices=("name", "date"),
                        help="order of the films inside a collection (this run only)")
    common.add_argument("--preset", choices=[*PRESETS, *PRESET_ALIASES],
                        help="naming preset (this run only)")
    common.add_argument("--offline", action="store_true",
                        help="no online metadata lookup (the local cache is still read)")
    sub.add_parser("plan", parents=[common], help="show the operations that would be performed")
    apply = sub.add_parser("apply", parents=[common], help="show the plan, ask, then perform it")
    apply.add_argument("--dry-run", action="store_true", help="show the plan only, write nothing")
    apply.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    apply.add_argument("--include-review", action="store_true",
                       help="also apply the items that need review (and their group)")
    clean = sub.add_parser("clean", help="detect (and optionally remove) junk files; dry run by default")
    clean.add_argument("paths", nargs="+", type=Path)
    how = clean.add_mutually_exclusive_group()
    how.add_argument("--dry-run", action="store_true", help="list only, write nothing (default)")
    how.add_argument("--confirm", action="store_true", help="list, ask 'Proceed? [y/N]', then execute")
    how.add_argument("--auto", action="store_true",
                     help="automatic categories only; requires cleanup.mode = \"auto\" in settings")
    clean.add_argument("--level", choices=("1", "2", "all"), default="1",
                       help="levels selected by --confirm (default: 1)")
    clean.add_argument("--delete", action="store_true",
                       help="PERMANENT deletion instead of quarantine (irreversible, typed confirmation)")
    clean.add_argument("--json", action="store_true", dest="as_json")
    clean.add_argument("--report", type=Path, help="also write the JSON report to this file")
    restore = sub.add_parser("restore", help="restore a cleanup batch from the quarantine")
    restore.add_argument("batch_id")
    undo = sub.add_parser("undo", help="undo an apply or cleanup batch")
    undo.add_argument("batch_id")
    hist = sub.add_parser("history", help="list the history batches")
    hist.add_argument("--json", action="store_true", dest="as_json")
    watched = sub.add_parser("watch", help="organise the watched folders").add_subparsers(
        dest="action", required=True)
    run = watched.add_parser("run", help="watch until interrupted")
    run.add_argument("--once", action="store_true", help="stop when nothing else can progress")
    run.add_argument("--dry-run", action="store_true", help="show what would move, write nothing")
    status = watched.add_parser("status", help="entries and their state")
    status.add_argument("--json", action="store_true", dest="as_json")
    events = watched.add_parser("log", help="recent events")
    events.add_argument("--limit", type=int, default=50)
    events.add_argument("--json", action="store_true", dest="as_json")
    watched.add_parser("pause", help="stop processing until resume")
    watched.add_parser("resume", help="process again")
    for name, text in (("retry", "process an entry again"), ("accept", "process a held entry, accepting reviews")):
        watched.add_parser(name, help=text).add_argument("entry_id")
    return parser


class _Stop:
    """A stop flag a signal handler can set safely (``threading.Event.set`` can deadlock there)."""

    def __init__(self) -> None:
        self.flag = False

    def is_set(self) -> bool:
        return self.flag

    def set(self, *_: object) -> None:
        self.flag = True

    def wait(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self.flag and time.monotonic() < end:
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))


def _watch_run(args: argparse.Namespace, settings: Settings) -> int:
    folders, errors = watch.parse_folders(settings)
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    if not any(f.enabled and f.supported for f in folders):
        print("No valid watched folder (add one in the app: Watched Folders…).", file=sys.stderr)
        return 2
    def show(level: str, path: str, message: str) -> None:
        if level == "info":  # warnings and errors already reach stderr through logging
            print(f"info: {path}: {message}", file=sys.stderr)

    watcher = watch.Watcher(settings, HistoryStore(), dry_run=args.dry_run, on_event=show)
    stop = _Stop()
    previous = {s: signal.signal(s, stop.set) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        watcher.open()
        print("watching " + ", ".join(str(f.path) for f in folders if f.enabled and f.supported),
              file=sys.stderr, flush=True)
        if not args.once:
            watcher.run(stop)
            return 0
        if not args.dry_run and watch.is_paused():
            print("The watcher is paused.", file=sys.stderr)
            return 0
        started = watcher.clock()
        deadline = time.monotonic() + watcher.grace + 4 * watcher.interval
        while not stop.is_set():
            watcher.tick(stop)
            if not watcher.pending() or time.monotonic() >= deadline:
                break
            stop.wait(watcher.interval)
        return 1 if watcher.troubled(started) else 0
    except watch.WatcherBusy as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        watcher.close()
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _cmd_watch(args: argparse.Namespace, settings: Settings) -> int:
    if args.action == "run":
        return _watch_run(args, settings)
    if args.action in ("pause", "resume"):
        watch.set_paused(args.action == "pause")
        print("paused" if args.action == "pause" else "resumed")
    elif args.action in ("retry", "accept"):
        try:
            (watch.retry if args.action == "retry" else watch.accept)(args.entry_id)
        except watch.WatchError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print("the watcher will look at it on its next pass")
    elif args.action == "status":
        rows, paused = watch.entries(), watch.is_paused()
        if args.as_json:
            print(json.dumps({"paused": paused, "entries": rows}, indent=2))
            return 0
        print("paused" if paused else "active")
        for r in rows:
            print(f"{r['id']}  {r['state']:<11} {r['path']}" + (f"  ({r['message']})" if r["message"] else ""))
    else:
        rows = watch.events(args.limit)
        if args.as_json:
            print(json.dumps(rows, indent=2))
            return 0
        for r in rows:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["at"]))
            print(f"{when}  {r['level']:<7} {r['path']}  {r['message']}")
    return 0


def _load_settings_readonly() -> Settings:
    """Load settings without ever writing (a corrupt file is ignored, not moved)."""
    path = settings_path()
    if path.exists():
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("Unreadable settings file %s; using defaults", path)
            return Settings()
        return load_settings(path)
    return Settings()


def _load_rules(path: Path | None) -> list[Rule]:
    if path is None:
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    rules, warnings = rules_from_dicts(data if isinstance(data, list) else [])
    for warning in warnings:
        log.warning("%s", warning)
    return rules


def _marker(op: Operation) -> str:
    if op.is_blocked:
        return "[BLOCKED]"
    return "[x]" if op.selected else "[ ]"


def _format_text(plan: OperationPlan, skipped: list[str]) -> str:
    lines: list[str] = []
    for op in plan.operations:
        lines.append(f"{_marker(op)} {op.source} -> {op.target}")
        if op.reason:
            lines.append(f"      {op.reason}")
        lines.extend(f"      conflict: {c.message}" for c in op.conflicts)
        lines.extend(f"      warning: {w}" for w in op.warnings)
        lines.extend(f"      error: {e}" for e in op.errors)
    lines.extend(f"skipped: {s}" for s in skipped)
    summary = plan.summary()
    lines.append("Summary: " + ", ".join(f"{k}={v}" for k, v in summary.items()))
    return "\n".join(lines)


def _human_size(size: int | None) -> str:
    value = float(size or 0)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB"


def _line(c: CleanupCandidate, marker: str = "") -> str:
    level = f"L{c.level}" if c.level else "--"
    action = c.executed_action or c.planned_action or "-"
    head = f"{marker}{level} {c.category or '-'} [{c.rule or '-'}] {c.path} ({_human_size(c.size)}) -> {action}"
    return f"{head} · {c.status}" + (f" · {c.message}" if c.message else "")


def _format_clean_text(report: CleanupReport, selected: set[str] | None, header: str,
                       legend: str = "") -> str:
    """``selected`` = paths that WOULD be applied (None: every candidate is selected)."""
    lines = [header]
    if legend:
        lines.append(legend)
    for c in report.candidates:
        marker = "[x] " if selected is None or str(c.path) in selected else "[ ] "
        lines.append(_line(c, marker))
    for title, entries in (("ignored", report.ignored), ("errors", report.errors)):
        lines.extend(f"{title}: {c.path} · {c.message}" for c in entries)
    sm = report.summary()
    lines.append(
        f"Summary: scanned={sm['scanned']} level1={sm['level1']} level2={sm['level2']} "
        f"protected={sm['protected']} ignored={sm['ignored']} quarantined={sm['quarantined']} "
        f"deleted={sm['deleted']} reclaimed={_human_size(sm['reclaimed_bytes'])} errors={sm['errors']} "
        f"(candidates total {_human_size(sm['size_total'])})")
    return "\n".join(lines)


def _ask(prompt: str, stream=None) -> str:
    out = stream or sys.stdout
    out.write(prompt)
    out.flush()
    return sys.stdin.readline().strip()


def _emit_clean(args: argparse.Namespace, report: CleanupReport, extra: dict, text: str) -> None:
    payload = {**extra, **report.to_dict()}
    if args.report is not None:
        args.report.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(payload, indent=2, ensure_ascii=False) if args.as_json else text)


def _cmd_clean(args: argparse.Namespace, settings: Settings) -> int:
    cfg = settings.cleanup
    paths = [Path(p).expanduser().absolute() for p in args.paths]
    if args.auto and cfg.mode != "auto":
        print('clean --auto is disabled: set "cleanup.mode": "auto" in settings.json (and enable '
              '"cleanup.categories.<category>.auto" for each category to automate), then retry.',
              file=sys.stderr)
        return 2
    if args.auto and args.delete:
        print("--auto cannot be combined with --delete (the action comes from cleanup.action).", file=sys.stderr)
        return 2
    if args.delete:
        cfg.action = "delete"
    mode = "auto" if args.auto else "confirm" if args.confirm else "dry_run"
    extra = {"mode": mode, "action": cfg.action, "dry_run": mode == "dry_run"}
    levels = {"1": (1,), "2": (2,), "all": (1, 2)}[args.level]

    if args.auto:
        try:
            report, _ = run_auto_cleanup(paths, settings, HistoryStore())
        except CleanupError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        _emit_clean(args, report, extra, _format_clean_text(report, None, f"Automatic cleanup ({cfg.action}):"))
        return 1 if report.summary()["errors"] else 0

    report = detect(paths, settings)
    if mode == "dry_run":
        wanted = {str(c.path) for c in select_candidates(report, settings, levels=levels)}
        legend = (f"[x] = would be applied with --confirm (levels: {args.level}), "
                  "[ ] = listed only, not selected")
        _emit_clean(args, report, extra, _format_clean_text(
            report, wanted, f"DRY RUN (nothing is written). Planned action: {cfg.action}", legend))
        return 1 if any(c.rule == "root-refused" for c in report.errors) else 0

    selected = select_candidates(report, settings, levels=levels)
    keys = {str(c.path) for c in selected}
    prompt_out = sys.stderr if args.as_json else sys.stdout
    if not selected:
        _emit_clean(args, report, extra, _format_clean_text(report, keys, "Nothing selected: nothing to do."))
        return 1 if report.errors else 0
    files = [c for c in selected if not c.is_dir]
    print(_format_clean_text(report, keys, f"Selected (levels: {args.level}, action: {cfg.action}):"),
          file=prompt_out)
    print(f"Total: {len(files)} file(s), {_human_size(sum(c.size or 0 for c in files))}", file=prompt_out)
    if cfg.action == "delete":
        print("WARNING: permanent deletion. Files cannot be restored.", file=prompt_out)
    if _ask("Proceed? [y/N] ", prompt_out).lower() not in ("y", "yes"):
        print("Aborted. Nothing was changed.", file=prompt_out)
        return 0
    if cfg.action == "delete" and _ask("Type 'delete' to confirm permanent deletion: ", prompt_out) != "delete":
        print("Aborted. Nothing was changed.", file=prompt_out)
        return 0
    result = execute_cleanup(report, selected, settings, HistoryStore(), action=cfg.action)
    if result is None:
        print("Nothing to do.", file=prompt_out)
    done = report.summary()
    text = _format_clean_text(report, keys, f"Cleanup done (batch {report.batch_id}):")
    if cfg.action == "quarantine" and done["quarantined"]:
        text += f"\nRestore with: cleanname-cli restore {report.batch_id}"
    _emit_clean(args, report, extra, text)
    return 1 if done["errors"] else 0


def _print_results(result: ExecutionReport, stream=None) -> None:
    for r in result.results:
        print(f"{r.state.value}: {r.source} -> {r.target}" + (f" ({r.message})" if r.message else ""),
              file=stream)


def _cmd_restore(args: argparse.Namespace, settings: Settings) -> int:
    """``restore`` (cleanup batches only) and ``undo`` (apply and cleanup batches)."""
    restore = args.command == "restore"
    store = HistoryStore()
    try:
        batch = store.resolve_batch(args.batch_id)
    except BatchIdError as exc:
        print(f"{exc}. Use `cleanname-cli history` to list the batch ids.", file=sys.stderr)
        return 2
    if restore and batch.kind != KIND_CLEANUP:
        print(f"batch {batch.id} is not a cleanup batch (kind: {batch.kind})", file=sys.stderr)
        return 2
    if batch.kind in (KIND_UNDO, KIND_EMPTY_QUARANTINE):
        print(f"batch {batch.id} cannot be undone (kind: {batch.kind})", file=sys.stderr)
        return 2
    if batch.undone:
        print(f"batch {batch.id} is already {'restored' if restore else 'undone'}", file=sys.stderr)
        return 2
    plan = store.build_undo_plan(batch.id, settings)
    for note in plan.warnings:
        print(f"note: {note}")
    if not plan.operations:
        print(f"nothing to {args.command}")
        return 1
    result = execute(plan, settings, history=store, kind=KIND_UNDO, undo_of=batch.id)
    _print_results(result)
    sm = result.summary()
    print(f"{'Restored' if restore else 'Undone'} {sm['done']} file(s); "
          f"skipped={sm['skipped']} failed={sm['failed']}")
    return 0 if sm["skipped"] == 0 and sm["failed"] == 0 else 1


def _cmd_history(args: argparse.Namespace) -> int:
    batches = HistoryStore().list_batches()
    if args.as_json:
        print(json.dumps([{"id": b.id, "created_at": b.created_at.isoformat(), "kind": b.kind,
                           "mode": b.mode, "counts": b.counts, "complete": b.complete,
                           "undone": b.undone} for b in batches], indent=2))
        return 0
    for b in batches:
        when = b.created_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        counts = " ".join(f"{k}={v}" for k, v in b.counts.items())
        print(f"{b.id}  {when}  {b.kind:<16} {counts}" + ("  [restored]" if b.undone else ""))
    if not batches:
        print("no batch")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s: %(message)s")
    args = _build_parser().parse_args(argv)
    settings = _load_settings_readonly()
    if args.command == "history":
        return _cmd_history(args)
    handler = {"watch": _cmd_watch, "clean": _cmd_clean, "restore": _cmd_restore, "undo": _cmd_restore,
               "apply": _cmd_plan, "plan": _cmd_plan}[args.command]
    if args.command == "plan":
        return handler(args, settings)
    try:
        return handler(args, settings)
    except OSError as exc:  # e.g. another CleanName holds the apply lock
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _cmd_plan(args: argparse.Namespace, settings: Settings) -> int:
    """``plan`` and ``apply``."""
    if args.movies_root is not None:
        settings.roots.movies = str(args.movies_root)
    if args.tv_root is not None:
        settings.roots.tv = str(args.tv_root)
    if args.depth is not None:
        settings.scan.max_depth = args.depth
    if args.collections is not None:
        settings.collections.mode = args.collections
    if args.collection_sort is not None:
        settings.collections.sort = args.collection_sort
    if args.preset is not None:
        apply_preset(settings, args.preset)
    mode = _MODES.get(args.mode or settings.default_mode, Mode.CLEAN)
    rules = _load_rules(args.rules)
    if mode is Mode.RENAME and not rules:
        log.warning("rename mode without --rules: nothing will change")

    paths = [Path(p).expanduser().absolute() for p in args.paths]
    planned = make_plan(paths, settings, mode, rules, online=not args.offline)
    applying = args.command == "apply"
    held = hold_review(planned) if applying and not args.include_review else []
    result, plan = planned.scan, planned.plan
    skipped = [f"{s.path} ({s.reason})" for s in result.skipped]

    if args.as_json:
        payload = {
            "mode": mode.value,
            "plan": to_jsonable(plan),
            "summary": plan.summary(),
            "items": [
                {
                    "id": i.id, "source": str(i.source), "role": i.role.value,
                    "media_type": i.media_type.value, "status": i.status.value,
                    "included": i.included, "proposed_name": i.proposed_name,
                    "target_path": str(i.target_path) if i.target_path else None,
                    "confidence": i.confidence, "warnings": i.warnings, "errors": i.errors,
                }
                for i in result.items
            ],
            "skipped": [{"path": str(s.path), "reason": s.reason} for s in result.skipped],
            "duplicates": [str(p) for p in result.duplicates],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(_format_text(plan, skipped))
    if not applying:
        return 0

    out = sys.stderr if args.as_json else sys.stdout  # --json: stdout holds the plan only
    for item in held:
        print(f"held for review: {item.source}", file=out)
    if args.dry_run:
        return 0
    if not plan.selected_ops():
        print("Nothing to apply.", file=out)
        return 0
    if not args.yes and _ask("Proceed? [y/N] ", out).lower() not in ("y", "yes"):
        print("Aborted. Nothing was changed.", file=out)
        return 0
    report = execute(plan, settings, history=HistoryStore())
    _print_results(report, out)
    sm = report.summary()
    print(f"Applied {sm['done']} operation(s); skipped={sm['skipped']} failed={sm['failed']} "
          f"(batch {report.batch_id})", file=out)
    print(f"Undo with: cleanname-cli undo {report.batch_id}", file=out)
    return 0 if sm["skipped"] == 0 and sm["failed"] == 0 else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
