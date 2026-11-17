from __future__ import annotations

import pytest

from cleanname.core.cleaner import clean_name
from cleanname.core.config import Settings
from cleanname.core.rename_rules import (
    CaseRule, InsertRule, RemoveRule, ReplaceRule, RuleError, SeparatorsRule, SequenceRule,
    SmartCleanRule, apply_rules, rules_from_dicts, rules_to_dicts,
)

S = Settings()


def run(name: str, *rules, index: int = 0, is_dir: bool = False) -> str:
    out, _ = apply_rules(name, list(rules), index=index, is_dir=is_dir, settings=S)
    return out


def test_replace_plain_case_insensitive_and_extension_kept() -> None:
    assert run("Foo bar.mkv", ReplaceRule("FOO", "baz")) == "baz bar.mkv"
    assert run("Foo.mkv", ReplaceRule("mkv", "avi")) == "Foo.mkv"  # stem only


def test_replace_case_sensitive_and_regex() -> None:
    assert run("Foo foo.mkv", ReplaceRule("foo", "x", case_sensitive=True)) == "Foo x.mkv"
    assert run("a1b22.mkv", ReplaceRule(r"(\d+)", r"[\1]", regex=True)) == "a[1]b[22].mkv"


def test_target_name() -> None:
    assert run("Foo.mkv", ReplaceRule("mkv", "mp4", target="name")) == "Foo.mp4"
    assert run("Foo.mkv", RemoveRule(r"\.mkv$", regex=True, target="name")) == "Foo"


def test_remove() -> None:
    assert run("Foo [1080p].mkv", RemoveRule(r"\[.*?\]", regex=True)) == "Foo.mkv"
    assert run("Foo bar.mkv", RemoveRule("bar")) == "Foo.mkv"


def test_insert() -> None:
    assert run("a.mkv", InsertRule("X", "start")) == "Xa.mkv"
    assert run("a.mkv", InsertRule("X", "end")) == "aX.mkv"
    assert run("abc.mkv", InsertRule("X", 1)) == "aXbc.mkv"
    assert run("abc.mkv", InsertRule("X", 99)) == "abcX.mkv"


@pytest.mark.parametrize("mode,expected", [
    ("upper", "HELLO WORLD.mkv"), ("lower", "hello world.mkv"),
    ("title", "Hello World.mkv"), ("sentence", "Hello world.mkv"),
])
def test_case(mode: str, expected: str) -> None:
    assert run("hELLO wORLD.mkv", CaseRule(mode)) == expected


def test_sequence_padding() -> None:
    assert run("a.mkv", SequenceRule(start=1, step=1, padding=3), index=4) == "005 - a.mkv"
    assert run("a.mkv", SequenceRule(start=10, step=5, padding=2, position="end", separator="_"),
               index=2) == "a_20.mkv"


def test_separators() -> None:
    assert run("a.b_c  d.mkv", SeparatorsRule()) == "a b c d.mkv"
    assert run("a.b_c.mkv", SeparatorsRule(dots=False, collapse=False)) == "a.b c.mkv"


def test_dir_has_no_extension() -> None:
    assert run("My.Folder.2020", SeparatorsRule(), is_dir=True) == "My Folder 2020"


def test_smart_clean_matches_clean_name() -> None:
    name = "The.Matrix.1999.1080p.BluRay.x264-GRP.mkv"
    assert run(name, SmartCleanRule()) == clean_name(name, settings=S).new_name


def test_disabled_rules_ignored_and_traces() -> None:
    out, traces = apply_rules(
        "a.mkv", [InsertRule("X", enabled=False), InsertRule("Y")], index=0, is_dir=False,
        settings=S)
    assert out == "Ya.mkv" and [t.rule for t in traces] == ["insert"]


@pytest.mark.parametrize("rule", [
    ReplaceRule("(", "x", regex=True), RemoveRule("[", regex=True),
])
def test_invalid_regex(rule) -> None:
    with pytest.raises(RuleError, match="Invalid regular expression"):
        run("a.mkv", rule)


def test_never_empty_never_slash() -> None:
    out, traces = apply_rules("abc.mkv", [RemoveRule("abc")], index=0, is_dir=False, settings=S)
    assert out == "abc.mkv" and any("empty" in t.detail for t in traces)
    assert "/" not in run("a.mkv", InsertRule("x/y"))


def test_serialization_round_trip() -> None:
    rules = [
        ReplaceRule("a", "b", regex=True, enabled=False), RemoveRule("c"), InsertRule("d", 3),
        CaseRule("upper"), SequenceRule(2, 3, 4, "end", "-"), SeparatorsRule(dots=False),
        SmartCleanRule(),
    ]
    data = rules_to_dicts(rules)
    assert data[0]["kind"] == "replace"
    back, warnings = rules_from_dicts(data)
    assert back == rules and warnings == []


def test_unknown_kind_and_invalid_entries() -> None:
    rules, warnings = rules_from_dicts([
        {"kind": "bogus"}, {"kind": "case", "mode": "nope"}, {"kind": "insert", "text": "x"}, 5,
    ])
    assert [r.kind for r in rules] == ["insert"] and len(warnings) == 3
