"""Rename mode: ordered, user-defined text rules applied to a name (pure, no disk access)."""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import ClassVar, Literal

from cleanname.core.classify import known_extensions
from cleanname.core.cleaner import clean_name
from cleanname.core.config import Settings
from cleanname.core.models import RuleTrace
from cleanname.core.normalize import (
    apply_title_case,
    collapse_spaces,
    sanitize_component,
    split_extension,
    truncate_name,
)

Target = Literal["stem", "name"]


class RuleError(ValueError):
    """A rule is invalid (for example a malformed regular expression)."""


@dataclass(slots=True)
class ReplaceRule:
    find: str
    replace: str
    regex: bool = False
    case_sensitive: bool = False
    target: Target = "stem"
    enabled: bool = True
    kind: ClassVar[str] = "replace"


@dataclass(slots=True)
class RemoveRule:
    find: str
    regex: bool = False
    case_sensitive: bool = False
    target: Target = "stem"
    enabled: bool = True
    kind: ClassVar[str] = "remove"


@dataclass(slots=True)
class InsertRule:
    text: str
    position: Literal["start", "end"] | int = "start"
    enabled: bool = True
    kind: ClassVar[str] = "insert"

    def __post_init__(self) -> None:
        pos = self.position
        if isinstance(pos, bool) or not (pos in ("start", "end") or isinstance(pos, int)):
            raise ValueError(f"invalid insert position: {pos!r}")


@dataclass(slots=True)
class CaseRule:
    mode: Literal["title", "upper", "lower", "sentence"] = "title"
    enabled: bool = True
    kind: ClassVar[str] = "case"

    def __post_init__(self) -> None:
        if self.mode not in ("title", "upper", "lower", "sentence"):
            raise ValueError(f"invalid case mode: {self.mode!r}")


@dataclass(slots=True)
class SequenceRule:
    start: int = 1
    step: int = 1
    padding: int = 2
    position: Literal["start", "end"] = "start"
    separator: str = " - "
    enabled: bool = True
    kind: ClassVar[str] = "sequence"

    def __post_init__(self) -> None:
        if self.position not in ("start", "end"):
            raise ValueError(f"invalid sequence position: {self.position!r}")


@dataclass(slots=True)
class SeparatorsRule:
    dots: bool = True
    underscores: bool = True
    collapse: bool = True
    enabled: bool = True
    kind: ClassVar[str] = "separators"


@dataclass(slots=True)
class SmartCleanRule:
    enabled: bool = True
    kind: ClassVar[str] = "smart_clean"


Rule = (ReplaceRule | RemoveRule | InsertRule | CaseRule | SequenceRule | SeparatorsRule
        | SmartCleanRule)

_RULE_TYPES: dict[str, type] = {
    cls.kind: cls
    for cls in (ReplaceRule, RemoveRule, InsertRule, CaseRule, SequenceRule, SeparatorsRule,
                SmartCleanRule)
}


def _substitute(text: str, find: str, repl: str, regex: bool, case_sensitive: bool) -> str:
    if not find:
        return text
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(find if regex else re.escape(find), flags)
    except re.error as exc:
        raise RuleError(f"Invalid regular expression {find!r}: {exc}") from exc
    try:
        if regex:
            return pattern.sub(repl, text)
        return pattern.sub(lambda _m: repl, text)
    except (re.error, IndexError) as exc:
        raise RuleError(f"Invalid replacement {repl!r} for {find!r}: {exc}") from exc


def _sentence_case(text: str) -> str:
    low = text.lower()
    for i, ch in enumerate(low):
        if ch.isalpha():
            return low[:i] + ch.upper() + low[i + 1:]
    return low


def _apply_one(
    rule: Rule, stem: str, ext: str, index: int, is_dir: bool, settings: Settings
) -> tuple[str, str, str]:
    """Apply one rule; return the new ``(stem, ext, detail)``."""
    exts = known_extensions(settings)

    def resplit(name: str) -> tuple[str, str]:
        return split_extension(name, is_dir, exts)

    if isinstance(rule, (ReplaceRule, RemoveRule)):
        repl = rule.replace if isinstance(rule, ReplaceRule) else ""
        if rule.target == "name":
            new_stem, new_ext = resplit(_substitute(
                stem + ext, rule.find, repl, rule.regex, rule.case_sensitive))
            return new_stem, new_ext, "target=name"
        return _substitute(stem, rule.find, repl, rule.regex, rule.case_sensitive), ext, ""
    if isinstance(rule, InsertRule):
        if rule.position == "start":
            return rule.text + stem, ext, "start"
        if rule.position == "end":
            return stem + rule.text, ext, "end"
        pos = max(0, min(int(rule.position), len(stem)))
        return stem[:pos] + rule.text + stem[pos:], ext, f"position={pos}"
    if isinstance(rule, CaseRule):
        if rule.mode == "upper":
            out = stem.upper()
        elif rule.mode == "lower":
            out = stem.lower()
        elif rule.mode == "sentence":
            out = _sentence_case(stem)
        else:
            out = apply_title_case(stem, "title")
        return out, ext, f"mode={rule.mode}"
    if isinstance(rule, SequenceRule):
        number = f"{rule.start + index * rule.step:0{max(rule.padding, 0)}d}"
        out = (number + rule.separator + stem if rule.position == "start"
               else stem + rule.separator + number)
        return out, ext, f"number={number}"
    if isinstance(rule, SeparatorsRule):
        out = stem
        if rule.dots:
            out = out.replace(".", " ")
        if rule.underscores:
            out = out.replace("_", " ")
        if rule.collapse:
            out = collapse_spaces(out)
        return out, ext, ""
    new_stem, new_ext = resplit(clean_name(stem + ext, is_dir=is_dir, settings=settings).new_name)
    return new_stem, new_ext, "clean_name"


def apply_rules(
    name: str, rules: list[Rule], *, index: int, is_dir: bool, settings: Settings
) -> tuple[str, list[RuleTrace]]:
    """Run the enabled ``rules`` in order on ``name``; the extension is preserved.

    One trace per enabled rule. The result is sanitised, never empty and never contains ``/``;
    if the chain empties the name, the original name is returned. May raise ``RuleError``.
    """
    traces: list[RuleTrace] = []
    stem, ext = split_extension(name, is_dir, known_extensions(settings))
    for rule in rules:
        if not rule.enabled:
            continue
        before = stem + ext
        stem, ext, detail = _apply_one(rule, stem, ext, index, is_dir, settings)
        traces.append(RuleTrace(rule.kind, before, stem + ext, detail))
    if not stem.strip(" ._-"):
        traces.append(RuleTrace("empty-guard", stem + ext, name, "empty result: name kept"))
        return name, traces
    clean = settings.clean
    safe = sanitize_component(stem, portable=clean.portable_names,
                              colon_replacement=clean.colon_replacement)
    safe, _ = truncate_name(safe, ext)
    result = (safe + ext).replace("/", "-")
    if result != stem + ext:
        traces.append(RuleTrace("sanitize", stem + ext, result, "unsafe characters or length"))
    return result, traces


def rules_to_dicts(rules: list[Rule]) -> list[dict]:
    """Serialise rules to JSON-friendly dicts (``kind`` plus the rule fields)."""
    return [{"kind": r.kind, **dataclasses.asdict(r)} for r in rules]


def rules_from_dicts(data: list[dict]) -> tuple[list[Rule], list[str]]:
    """Rebuild rules; unknown kinds and invalid entries are skipped with a warning."""
    rules: list[Rule] = []
    warnings: list[str] = []
    for pos, entry in enumerate(data):
        if not isinstance(entry, dict):
            warnings.append(f"rule #{pos + 1}: not an object, ignored")
            continue
        kind = entry.get("kind")
        cls = _RULE_TYPES.get(kind) if isinstance(kind, str) else None
        if cls is None:
            warnings.append(f"rule #{pos + 1}: unknown kind {kind!r} ignored")
            continue
        names = {f.name for f in dataclasses.fields(cls)}
        try:
            rules.append(cls(**{k: v for k, v in entry.items() if k in names}))
        except (TypeError, ValueError) as exc:
            warnings.append(f"rule #{pos + 1} ({kind}): invalid, ignored ({exc})")
    return rules, warnings
