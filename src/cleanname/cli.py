"""Read-only command line: ``cleanname-cli plan PATHS...`` prints the plan, never executes it."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from cleanname.core.analysis import analyze_items, make_context
from cleanname.core.inplace import analyze_plex
from cleanname.core.config import Settings, load_settings, settings_path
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


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s: %(message)s")
    args = _build_parser().parse_args(argv)
    settings = _load_settings_readonly()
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
