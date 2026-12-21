"""pedigree - a hash for each definition in some Python code that moves
when it, or anything it depends on, changes.

    pedigree list src                    every definition and its pedigree
    pedigree record src tests            save into .pp; show what moved, and why
    pedigree show NAME                   one definition: tags and pins
    pedigree tag Dev.Good                tag every recorded definition
    pedigree tag Tested.Unit tests --reach    tests, and all they depend on
    pedigree tag Dev.Good --from src     tag what's in src now, recorded or not
    pedigree untag Dev.Good pkg.mod.f    clear a tag (an event too)
    pedigree find Tested.Unit            the recorded definitions with a tag
    pedigree init                        make .pp a cit store
    pedigree path                        where the store is

The store is `--pp DIR` if given, else $PEDIGREE_PP if set, else the
nearest `.pp` at or above here, else `.pp` at the project's root. NAME is a full name or a
prefix of one ("pkg.mod" is all of the module); to tag, a file or folder
works too (`tests` is every definition in it).
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from . import store as st
from . import vcs
from .scan import scan
from .state import Moved, Pedigree, closure, empty, observe

SHORT = 12
MOST_PINS = 4


# ===================================================================
# Showing
# ===================================================================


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
    if moved.was:
        return f"moved from {moved.was}"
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


def show_lines(pp: Path, pedigree: Pedigree, name: str) -> list[str]:
    """A definition: its pedigree, tags, and each thing it pins."""
    node = pedigree.nodes[name]
    found = locations(pedigree)
    values = pedigree.domains.value
    lines = [
        f"{node.digest}  {where(found, name)}  {name}",
        f"  tags: {', '.join(sorted(st.tags(pp, node.digest))) or '-'}",
    ]
    for used, pin in sorted(node.depends.items()):
        kind = values.get(used, {}).get("kind", "?")
        lines.append(f"  {short(pin)}  {kind:<8}  {where(found, used)}  {used}")
    return lines


# ===================================================================
# Choosing
# ===================================================================


def under(name: str, pattern: str) -> bool:
    return name == pattern or name.startswith(f"{pattern}.")


def in_path(location: str, path: Path) -> bool:
    file = Path(location.rpartition(":")[0])
    return file.resolve().is_relative_to(path.resolve()) if location else False


def select(pedigree: Pedigree, patterns: Sequence[str]) -> list[str]:
    """The definitions a pattern chooses: a name and everything under it
    ("pkg.mod" takes "pkg.mod.f"), or, for a file or folder that exists,
    every definition in it. Every definition if there are no patterns."""
    names = sorted(pedigree.nodes)
    if not patterns:
        return names
    found = locations(pedigree)
    paths = [Path(p) for p in patterns if Path(p).exists()]
    return [
        n
        for n in names
        if any(under(n, p) for p in patterns)
        or any(in_path(found.get(n, ""), path) for path in paths)
    ]


def resolve(pedigree: Pedigree, text: str) -> str | None:
    """A name, or the name whose pedigree starts with `text`."""
    if text in pedigree.nodes:
        return text
    found = [n for n, node in pedigree.nodes.items() if node.digest.startswith(text)]
    return found[0] if len(found) == 1 else None


# ===================================================================
# Actions
# ===================================================================


def stamp() -> dict:
    return {"author": getpass.getuser(), "time": int(time.time())}


def run_list(args) -> list[str]:
    pedigree = empty()
    observe(pedigree, scan(args.paths))
    return all_lines(pedigree)


def run_record(args) -> list[str]:
    pedigree = st.load(args.pp)
    moved = observe(pedigree, scan(args.paths))
    st.save(args.pp, pedigree)
    vcs.commit(args.pp, f"record {len(moved)} moved", **stamp())
    found = locations(pedigree)
    return [moved_line(found, m) for m in moved] or ["unchanged"]


def run_show(args) -> list[str]:
    pedigree = st.load(args.pp)
    name = resolve(pedigree, args.name)
    if name is None:
        raise st.StoreError(f"no recorded definition {args.name!r} in {args.pp}")
    return show_lines(args.pp, pedigree, name)


def run_tag(args, value: bool) -> list[str]:
    """Adds an event for the tag to each chosen definition's pedigree."""
    st.check_tag(args.tag)
    pedigree = st.load(args.pp)
    if args.source:
        pedigree = empty()
        observe(pedigree, scan(args.source))
    chosen = select(pedigree, args.names)
    if args.reach:
        chosen = sorted(closure(pedigree, chosen))
    if not chosen:
        raise st.StoreError("nothing to tag (record first, or use --from)")
    event = st.Event(args.tag, value, note=args.note, **stamp())
    count = st.add_event(args.pp, [pedigree.nodes[n].digest for n in chosen], event)
    verb = "tagged" if value else "untagged"
    vcs.commit(args.pp, f"{verb} {args.tag}: {count}", **stamp())
    return [f"{verb}: {args.tag} on {count} pedigrees ({len(chosen)} definitions)"]


def run_find(args) -> list[str]:
    st.check_tag(args.tag)
    pedigree = st.load(args.pp)
    found = locations(pedigree)
    digests = {name: node.digest for name, node in pedigree.nodes.items()}
    return [
        f"{short(digests[name])}  {where(found, name)}  {name}"
        for name in st.with_tag(args.pp, digests, args.tag)
    ]


def run_init(args) -> list[str]:
    return [vcs.init(args.pp, **stamp())]


def run_path(args) -> list[str]:
    return [str(args.pp)]


# ===================================================================
# Parsing
# ===================================================================


def parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--pp",
        type=Path,
        help="the store (default: $PEDIGREE_PP, the nearest .pp, or .pp at "
        "the project root)",
    )
    p = argparse.ArgumentParser(
        prog="pedigree",
        description="A hash for each definition in some Python code, which "
        "moves when it or anything it depends on changes.",
        epilog=__doc__.split("\n\n", 1)[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = p.add_subparsers(dest="action", required=True)

    def action(name, run, help):
        sub = actions.add_parser(name, parents=[common], help=help)
        sub.set_defaults(run=run)
        return sub

    paths = {"nargs": "+", "type": Path, "help": "Python files or folders"}
    action("list", run_list, "every definition and its pedigree").add_argument(
        "paths", **paths
    )
    action("record", run_record, "save into the store; show what moved").add_argument(
        "paths", **paths
    )
    action("show", run_show, "one definition: tags and pins").add_argument(
        "name", help="a name, or the start of a pedigree"
    )
    for name, value in (("tag", True), ("untag", False)):
        sub = action(name, lambda a, v=value: run_tag(a, v), f"{name} definitions")
        sub.add_argument("tag", help="a dotted name: Tested.Unit, Dev.Good")
        sub.add_argument(
            "names", nargs="*", help="names, prefixes, or paths (default: all)"
        )
        sub.add_argument(
            "--from",
            dest="source",
            nargs="+",
            type=Path,
            help="choose from a scan of these paths, not the recorded state",
        )
        sub.add_argument(
            "--reach", action="store_true", help="and everything they depend on"
        )
        sub.add_argument("--note", default="", help="kept with the event")
    action("find", run_find, "recorded definitions with a tag").add_argument("tag")
    action("init", run_init, "make the store a cit store")
    action("path", run_path, "where the store is")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    args.pp = args.pp or st.chosen(os.environ, Path.cwd())
    try:
        lines = args.run(args)
    except (OSError, SyntaxError, st.StoreError) as error:
        print(f"pedigree: {error}", file=sys.stderr)
        return 1
    if lines:
        print("\n".join(lines))
    return 0
