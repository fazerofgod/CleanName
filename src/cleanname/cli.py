"""Command line: ``plan`` (read-only), ``clean`` (junk-file cleanup, dry run by default),
``restore`` (undo a cleanup batch) and ``history``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from cleanname.core.analysis import analyze_items, make_context
from cleanname.core.inplace import analyze_plex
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
from cleanname.core.executor import execute
from cleanname.core.history import KIND_CLEANUP, KIND_UNDO, BatchIdError, HistoryStore
from cleanname.core.models import Mode, Operation, OperationPlan, to_jsonable
from cleanname.core.parsing import get_parser
from cleanname.core.planner import build_plan, protected_dirs_for
from cleanname.core.rename_rules import Rule, rules_from_dicts
from cleanname.core.scanner import ScanResult, scan

log = logging.getLogger("cleanname.cli")
_MODES = {"clean": Mode.CLEAN, "rename": Mode.RENAME, "organize": Mode.ORGANIZE, "plex": Mode.PLEX}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cleanname-cli", description="CleanName (read-only).")
    sub = parser.add_subparsers(dest="command", required=True)
    plan = sub.add_parser("plan", help="show the operations that would be performed")
    plan.add_argument("paths", nargs="+", type=Path)
    plan.add_argument("--mode", choices=sorted(_MODES), default=None)
    plan.add_argument("--json", action="store_true", dest="as_json")
    plan.add_argument("--movies-root", type=Path)
    plan.add_argument("--tv-root", type=Path)
    plan.add_argument("--depth", type=int)
    plan.add_argument("--rules", type=Path, help="JSON file with rename rules")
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
    hist = sub.add_parser("history", help="list the history batches")
    hist.add_argument("--json", action="store_true", dest="as_json")
    return parser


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


def _cmd_restore(args: argparse.Namespace, settings: Settings) -> int:
    store = HistoryStore()
    try:
        batch = store.resolve_batch(args.batch_id)
    except BatchIdError as exc:
        print(f"{exc}. Use `cleanname-cli history` to list the batch ids.", file=sys.stderr)
        return 2
    if batch.kind != KIND_CLEANUP:
        print(f"batch {batch.id} is not a cleanup batch (kind: {batch.kind})", file=sys.stderr)
        return 2
    if batch.undone:
        print(f"batch {batch.id} is already restored", file=sys.stderr)
        return 2
    plan = store.build_undo_plan(batch.id, settings)
    for note in plan.warnings:
        print(f"note: {note}")
    if not plan.operations:
        print("nothing to restore")
        return 1
    result = execute(plan, settings, history=store, kind=KIND_UNDO, undo_of=batch.id)
    for r in result.results:
        print(f"{r.state.value}: {r.source} -> {r.target}" + (f" ({r.message})" if r.message else ""))
    sm = result.summary()
    print(f"Restored {sm['done']} file(s); skipped={sm['skipped']} failed={sm['failed']}")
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
    if args.command == "clean":
        return _cmd_clean(args, settings)
    if args.command == "restore":
        return _cmd_restore(args, settings)
    if args.command == "history":
        return _cmd_history(args)
    if args.movies_root is not None:
        settings.roots.movies = str(args.movies_root)
    if args.tv_root is not None:
        settings.roots.tv = str(args.tv_root)
    if args.depth is not None:
        settings.scan.max_depth = args.depth
    mode = _MODES.get(args.mode or settings.default_mode, Mode.CLEAN)
    rules = _load_rules(args.rules)
    if mode is Mode.RENAME and not rules:
        log.warning("rename mode without --rules: nothing will change")

    paths = [Path(p).expanduser().absolute() for p in args.paths]
    if mode is Mode.PLEX:  # in place: every dropped path is analysed within its parent folder
        result = ScanResult()
        for path in paths:
            part = scan([path], settings, mode, existing={i.source for i in result.items})
            for item in part.items:
                item.scope_root = path.parent
            result.items.extend(part.items)
            result.skipped.extend(part.skipped)
            result.duplicates.extend(part.duplicates)
            result.warnings.extend(part.warnings)
            result.limit_exceeded = result.limit_exceeded or part.limit_exceeded
    else:
        result = scan(paths, settings, mode)
    for warning in result.warnings:
        log.warning("%s", warning)
    if result.limit_exceeded:
        log.warning("item limit (%d) reached: scan truncated", settings.scan.max_items)
    if mode is Mode.PLEX:
        analyze_plex(result.items, settings, get_parser(settings.parsing.second_opinion))
    else:
        analyze_items(result.items, make_context(settings, mode, rules))
    plan = build_plan(result.items, mode, settings)
    plan.protected_dirs = protected_dirs_for(
        sorted({i.scope_root for i in result.items if i.scope_root}, key=str) if mode is Mode.PLEX
        else paths, settings)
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
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
