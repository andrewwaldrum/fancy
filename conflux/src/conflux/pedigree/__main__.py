"""pedigree - a hash for each definition in some Python code that moves
when anything it depends on moves.

    pedigree src                      every definition and its pedigree
    pedigree src --state ped.json     record into ped.json; show what moved
    pedigree src --show NAME          one definition and what it depends on
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from .scan import scan
from .state import Moved, Pedigree, empty, load, observe, save

SHORT = 12
MOST_PINS = 4


# TODO i do not like using __main__ unless it is nevessary.  move to pedigree.py or similar.
def where(locations: Mapping[str, str], name: str) -> str:
    """A definition's file and line, relative to here, or the package's
    source ("pypi", "stdlib")."""
    source = locations.get(name, "")
    path, _, line = source.rpartition(":")
    if not path:
        return source
    return f"{os.path.relpath(path)}:{line}"


def locations(pedigree: Pedigree) -> dict[str, str]:
    return {name: f.get("source", "") for name, f in pedigree.domains.value.items()}


def short(digest: str | None) -> str:
    return (digest or "-")[:SHORT].ljust(SHORT)


def why(moved: Moved) -> str:
    if moved.before is None:
        return "new"
    if moved.after is None:
        return "gone"
    reasons = ["code"] if moved.content else []
    names = sorted(moved.pins)
    reasons += names[:MOST_PINS]
    if len(names) > MOST_PINS:
        reasons.append(f"+{len(names) - MOST_PINS} more")
    return ", ".join(reasons)


def moved_line(found: Mapping[str, str], moved: Moved) -> str:
    return (
        f"{short(moved.before)} -> {short(moved.after)}  "
        f"{where(found, moved.name)}  {moved.name}  ({why(moved)})"
    )


def all_lines(pedigree: Pedigree) -> list[str]:
    found = locations(pedigree)
    return [
        f"{short(node.digest)}  {where(found, name)}  {name}"
        for name, node in sorted(pedigree.nodes.items())
    ]


def show_lines(pedigree: Pedigree, name: str) -> list[str]:
    """A definition, and each thing it depends on with the version pinned."""
    node = pedigree.nodes.get(name)
    if node is None:
        return []
    found = locations(pedigree)
    values = pedigree.domains.value
    lines = [f"{short(node.digest)}  {where(found, name)}  {name}"]
    for used, pin in sorted(node.depends.items()):
        kind = values.get(used, {}).get("kind", "?")
        lines.append(f"  {short(pin)}  {kind:<8}  {where(found, used)}  {used}")
    return lines


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pedigree",
        description="A hash for each definition in some Python code, which "
        "moves when it or anything it depends on moves.",
    )
    p.add_argument("paths", nargs="+", type=Path, help="Python files or folders")
    p.add_argument(
        "--state", type=Path, help="record into this file; show what moved since"
    )
    p.add_argument("--show", metavar="NAME", help="one definition and its pins")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        scans = scan(args.paths)
    except (OSError, SyntaxError) as error:
        print(f"pedigree: {error}", file=sys.stderr)
        return 1
    pedigree = load(args.state) if args.state else empty()
    moved = observe(pedigree, scans)
    if args.state:
        save(pedigree, args.state)

    if args.show:
        lines = show_lines(pedigree, args.show)
        if not lines:
            print(f"pedigree: no definition {args.show!r}", file=sys.stderr)
            return 1
    elif args.state:
        found = locations(pedigree)
        lines = [moved_line(found, m) for m in moved] or ["unchanged"]
    else:
        lines = all_lines(pedigree)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
