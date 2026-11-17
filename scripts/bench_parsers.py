"""Benchmark the current guessit pipeline against neurelease on the release corpus.

Usage: ``.venv/bin/python scripts/bench_parsers.py``. Needs the optional ``neurelease`` package
for the second column; without it only guessit is measured.
"""

from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from corpus_scoring import FIELDS, case_id, field_results, load_corpus  # noqa: E402

from cleanname.core.models import ReleaseInfo  # noqa: E402
from cleanname.core.parsing import GuessitParser  # noqa: E402
from cleanname.core.parsing.base import ReleaseParser, reading_key  # noqa: E402
from cleanname.core.parsing.neurelease_adapter import NeureleaseParser  # noqa: E402


class Run:
    """Results of one parser over the corpus."""

    def __init__(self, parser: ReleaseParser) -> None:
        self.name = parser.name
        self.infos: list[ReleaseInfo | None] = []
        self.errors: list[str] = []
        self.seconds = 0.0
        self.parser = parser

    def run(self, cases: list[dict[str, Any]]) -> None:
        self.parser.parse("warm.up.2000.1080p.BluRay.x264-GRP")  # exclude model/rules loading
        for case in cases:
            start = time.perf_counter()
            try:
                info = self.parser.parse(case["name"], is_dir=case["is_dir"])
            except Exception as exc:  # report, never abort the benchmark
                info = None
                self.errors.append(f"{case_id(case)}: {type(exc).__name__}: {exc}")
            self.seconds += time.perf_counter() - start
            self.infos.append(info)


def describe(info: ReleaseInfo | None) -> str:
    if info is None or not info.title:
        return "<none>"
    parts = [info.title]
    if info.year:
        parts[0] += f" ({info.year})"
    if info.season is not None or info.episodes:
        parts.append(f"S{info.season if info.season is not None else '?'}E{info.episodes}")
    if isinstance(info.air_date, date):
        parts.append(info.air_date.isoformat())
    parts.append(info.media_type.value)
    return " ".join(parts)


def key_signature(info: ReleaseInfo | None) -> tuple[Any, ...]:
    return ("<none>",) if info is None or not info.title else reading_key(info)


def main() -> int:
    cases = load_corpus()
    runs = [Run(GuessitParser())]
    if NeureleaseParser.is_available():
        runs.append(Run(NeureleaseParser()))
    else:
        print("neurelease not installed: only guessit is measured\n")
    for run in runs:
        run.run(cases)

    print(f"Corpus: {len(cases)} names ({date.today().isoformat()})\n")
    header = f"{'metric':<26}" + "".join(f"{r.name:>14}" for r in runs)
    print(header)
    print("-" * len(header))
    results = [[field_results(i, c) for i, c in zip(r.infos, cases, strict=True)] for r in runs]
    for name in FIELDS:
        row = f"{name:<26}"
        for res in results:
            scored = [x[name] for x in res if name in x]
            row += f"{100 * sum(scored) / len(scored):>13.1f}%"
        print(row)
    row = f"{'all correct':<26}"
    for res in results:
        row += f"{100 * sum(all(x.values()) for x in res) / len(cases):>13.1f}%"
    print(row)
    row = f"{'mean ms / name':<26}"
    for r in runs:
        row += f"{1000 * r.seconds / len(cases):>14.2f}"
    print(row)

    for r, res in zip(runs, results, strict=True):
        print(f"\n== {r.name}: wrong cases ==")
        for case, info, x in zip(cases, r.infos, res, strict=True):
            bad = [k for k, ok in x.items() if not ok]
            if bad:
                print(f"- {case_id(case)}\n    fields {bad}; read: {describe(info)}")
        print(f"errors: {len(r.errors)}")
        for err in r.errors:
            print(f"  {err}")

    if len(runs) == 2:
        print("\n== disagreements on title/year/season/episodes ==")
        a, b = runs
        agree = 0
        for case, ia, ib, ra, rb in zip(cases, a.infos, b.infos, results[0], results[1], strict=True):
            if key_signature(ia) == key_signature(ib):
                agree += 1
                continue
            who = "guessit right" if all(ra.values()) else ("neurelease right" if all(rb.values()) else "both wrong")
            print(f"- {case_id(case)} [{who}]\n    guessit:    {describe(ia)}\n    neurelease: {describe(ib)}")
        print(f"agreement: {agree}/{len(cases)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
