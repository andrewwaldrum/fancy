"""Compares two benchmark reports step by step.

    python3.12 benchmarks/compare.py OLD.json NEW.json [--threshold 0.1] [--out FILE]

A ratio below 1 is faster. Changes beyond the threshold (10% by default)
are marked. Steps only in one report are listed as missing. Writes
Markdown to stdout, or to --out.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

Key = tuple[str, str]
"""(scenario, step)."""


@dataclass(frozen=True)
class Row:
    scenario: str
    op: str
    old: float | None
    new: float | None

    @property
    def ratio(self) -> float | None:
        if self.old is None or self.new is None or self.old <= 0:
            return None
        return self.new / self.old


def times(report: dict, kind: str = "cit") -> dict[Key, float]:
    """Each step's wall time, by (scenario, step), for steps of `kind`."""
    return {
        (s["name"], step["op"]): step["seconds"]
        for s in report["scenarios"]
        for step in s["steps"]
        if step["kind"] == kind and step["ok"]
    }


def rows(old: dict, new: dict, kind: str = "cit") -> list[Row]:
    a, b = times(old, kind), times(new, kind)
    keys = list(a) + [k for k in b if k not in a]
    return [Row(s, op, a.get((s, op)), b.get((s, op))) for s, op in keys]


def totals(found: Iterable[Row]) -> dict[str, Row]:
    """Per scenario, the total of the steps both reports have."""
    sums: dict[str, list[float]] = {}
    for row in found:
        if row.old is not None and row.new is not None:
            pair = sums.setdefault(row.scenario, [0.0, 0.0])
            pair[0] += row.old
            pair[1] += row.new
    return {s: Row(s, "total", o, n) for s, (o, n) in sums.items()}


def mark(ratio: float | None, threshold: float) -> str:
    if ratio is None:
        return "missing"
    if ratio < 1 - threshold:
        return "faster"
    if ratio > 1 + threshold:
        return "SLOWER"
    return ""


def cell(seconds: float | None) -> str:
    return "-" if seconds is None else f"{seconds:.3f}"


def table(found: list[Row], threshold: float) -> list[str]:
    lines = [
        "| scenario | step | old s | new s | ratio | |",
        "|---|---|---:|---:|---:|---|",
    ]
    for r in found:
        ratio = "-" if r.ratio is None else f"{r.ratio:.2f}"
        lines.append(
            f"| {r.scenario} | {r.op} | {cell(r.old)} | {cell(r.new)} | {ratio} "
            f"| {mark(r.ratio, threshold)} |"
        )
    return lines


def describe(report: dict) -> str:
    src = report["source"]
    return (
        f"{report['label']} ({report['created']}, {src['branch']} "
        f"{src['commit'][:12]}{', src modified' if src['dirty'] else ''})"
    )


def compare(old: dict, new: dict, threshold: float = 0.1) -> str:
    found = rows(old, new)
    lines = [
        "# cit performance comparison",
        "",
        f"- old: {describe(old)}",
        f"- new: {describe(new)}",
    ]
    if old["settings"] != new["settings"]:
        lines.append(
            f"- note: the settings differ: {old['settings']} vs {new['settings']}"
        )
    lines += ["", "## Totals", "", *table(list(totals(found).values()), threshold)]
    lines += ["", "## Steps", "", *table(found, threshold)]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Compare two benchmark reports.")
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--threshold", type=float, default=0.1)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    text = compare(
        json.loads(args.old.read_text()),
        json.loads(args.new.read_text()),
        args.threshold,
    )
    if args.out:
        args.out.write_text(text)
        print(f"wrote {args.out}")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
