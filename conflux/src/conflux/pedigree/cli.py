"""pedigree - a hash for each definition in some Python code that moves
when it, or anything it depends on, changes.

    pedigree list                        every definition here and its pedigree
    pedigree list src --at main          ... as it is at a revision
    pedigree diff main                   what moved from main to the work tree
    pedigree diff HEAD~3 HEAD src        ... between revisions, under src
    pedigree record src tests            save into .pp; show what moved, and why
    pedigree show NAME                   one definition: tags and pins
    pedigree tag Dev.Good                tag every recorded definition
    pedigree tag Tested.Unit tests --reach    tests, and all they depend on
    pedigree tag Dev.Good --at v1.0      tag every definition at a revision
    pedigree untag Dev.Good pkg.mod.f    clear a tag (an event too)
    pedigree find Tested.Unit            the recorded definitions with a tag
    pedigree status                      how many definitions; how many per tag
    pedigree workbook > quality.csv      tags as a CSV to edit ...
    pedigree ingest quality.csv          ... and read back: edits become events
    pedigree init                        make .pp a cit store
    pedigree path                        where the store is

Paths default to here. A revision is read from the nearest repository's
objects (cit or git) without checking anything out. The store is `--pp
DIR` if given, else $PEDIGREE_PP if set, else the nearest `.pp` at or
above here, else `.pp` at the project's root. NAME is a full name or a
prefix of one ("pkg.mod" is all of the module); to tag, a file or folder
works too (`tests` is every definition in it)."""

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
from . import workbook as wb
from .scan import scan_tree
from .trees import TreeError, tree_at
from .state import Moved, Pedigree, closure, empty, observe

SHORT = 12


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
    reasons += names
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


def scanned(paths: Sequence[Path], at: str | None = None) -> Pedigree:
    """A fresh pedigree of the paths, in the work tree or at a revision."""
    pedigree = empty()
    observe(pedigree, scan_tree(tree_at(at, paths or ["."])))
    return pedigree


def run_list(args) -> list[str]:
    return all_lines(scanned(args.paths, args.at))


def revisions_and_paths(words: Sequence[str]) -> tuple[list[str], list[str]]:
    """Words that exist here are paths; the others are revisions."""
    paths = [w for w in words if Path(w).exists()]
    return [w for w in words if w not in paths], paths or ["."]


def run_diff(args) -> list[str]:
    revs, paths = revisions_and_paths([args.old, *args.rest])
    if len(revs) > 2:
        raise TreeError(f"at most two revisions, and no such paths: {revs[2:]}")
    pedigree = scanned(paths, revs[0])
    new = revs[1] if len(revs) > 1 else None
    moved = observe(pedigree, scan_tree(tree_at(new, paths)))
    found = locations(pedigree)
    return [moved_line(found, m) for m in moved] or ["unchanged"]


def run_record(args) -> list[str]:
    """Records into the store; shows what moved since the last record (the
    first time, when everything is new, just how many)."""
    pedigree = st.load(args.pp)
    first = not pedigree.nodes
    moved = observe(pedigree, scan_tree(tree_at(args.at, args.paths or ["."])))
    st.save(args.pp, pedigree)
    vcs.commit(args.pp, f"record {len(moved)} moved", **stamp())
    if first:
        return [f"recorded: {len(pedigree.nodes)} definitions (the first record)"]
    found = locations(pedigree)
    return [moved_line(found, m) for m in moved] or ["unchanged"]


def run_status(args) -> list[str]:
    """The store: where, how many definitions, and how many have each tag."""
    digests = st.digests(args.pp)
    counts: dict[str, int] = {}
    for digest in digests.values():
        for tag in st.tags(args.pp, digest):
            counts[tag] = counts.get(tag, 0) + 1
    kind = "a cit store" if vcs.is_versioned(args.pp) else "a folder"
    shown = os.path.relpath(args.pp)
    return [
        f"store: {shown} ({kind})",
        f"recorded: {len(digests)} definitions",
        *(f"{tag}: {n} of {len(digests)}" for tag, n in sorted(counts.items())),
    ]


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
    if args.source or args.at:
        pedigree = scanned(args.source, args.at)
    chosen = select(pedigree, args.names)
    if args.reach:
        chosen = sorted(closure(pedigree, chosen))
    if not chosen:
        raise st.StoreError("nothing to tag (record first, or use --from)")
    note = args.note or (f"at {args.at}" if args.at else "")
    event = st.Event(args.tag, value, note=note, **stamp())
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


# TODO: is this in or out?  name not clear.  Suggest generate_workbook
def run_workbook(args) -> list[str]:
    """The recorded definitions (or those chosen) and their tags, as CSV."""
    pedigree = st.load(args.pp)
    values = pedigree.domains.value
    kinds = {n: f.get("kind", "") for n, f in values.items()}
    found = locations(pedigree)
    wheres = {n: where(found, n) for n in pedigree.nodes}
    digests = {n: node.digest for n, node in pedigree.nodes.items()}
    rows = wb.rows_of(args.pp, select(pedigree, args.names), digests, kinds, wheres)
    text = wb.write(rows)
    if args.out:
        args.out.write_text(text)
        return [f"wrote: {args.out} ({len(rows)} definitions)"]
    sys.stdout.write(text)
    return []


def run_ingest(args) -> list[str]:
    """Reads a workbook back: each changed cell becomes an event."""
    rows = wb.read(args.file.read_text())
    edits = wb.edits(args.pp, rows)
    digests = st.digests(args.pp)
    lines = [
        f"{'tag' if e.value else 'untag'} {e.tag}  {e.name}  {short(e.pedigree)}"
        + (f"  ({e.note})" if e.note else "")
        for e in edits
    ]
    old = wb.stale([r for r in rows if r.name in {e.name for e in edits}], digests)
    if old:
        lines.append(f"note: {len(old)} of these rows are for older code than recorded")
    if args.check:
        return lines or ["no changes"]
    count = wb.apply(args.pp, edits, **stamp())
    if count:
        vcs.commit(args.pp, f"ingest {args.file.name}: {count} events", **stamp())
    return [*lines, f"ingested: {count} events from {args.file}"]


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
    p.add_argument("-C", metavar="DIR", type=Path, help="run as if started in DIR")
    actions = p.add_subparsers(dest="action", required=True)

    def action(name, run, help):
        sub = actions.add_parser(name, parents=[common], help=help)
        sub.set_defaults(run=run)
        return sub

    paths = {"nargs": "*", "type": Path, "help": "Python files or folders (.)"}
    at = {"metavar": "REV", "help": "as at a revision, read from the repository"}
    for name, run, help in (
        ("list", run_list, "every definition and its pedigree"),
        ("record", run_record, "save into the store; show what moved"),
    ):
        sub = action(name, run, help)
        sub.add_argument("paths", **paths)
        sub.add_argument("--at", **at)
    sub = action("diff", run_diff, "what moved between revisions")
    sub.add_argument("old", help="a revision")
    sub.add_argument(
        "rest", nargs="*", help="another revision (default: the work tree); paths"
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
        sub.add_argument("--at", help="choose from a scan at a revision", **{})
        sub.add_argument(
            "--reach", action="store_true", help="and everything they depend on"
        )
        sub.add_argument("--note", default="", help="kept with the event")
    action("find", run_find, "recorded definitions with a tag").add_argument("tag")
    action("status", run_status, "the store: definitions, and counts of each tag")
    # TODO: consider adding a "generate_workbook" command here
    sub = action("workbook", run_workbook, "tags as CSV, to edit and ingest")
    sub.add_argument("names", nargs="*", help="names, prefixes, or paths (all)")
    sub.add_argument("--out", type=Path, help="write here, not to stdout")
    sub = action("ingest", run_ingest, "read an edited workbook back")
    sub.add_argument("file", type=Path)
    sub.add_argument("--check", action="store_true", help="show, don't apply")
    # TODO:  why run_ everything? suggest pedigree_init.
    action("init", run_init, "make the store a cit store")
    # TODO run_path is bad.  pedigree_path or get_pedigree_path, or pedigree_get_path
    action("path", run_path, "where the store is")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    # TODO Started what?  pd_initial_path? I have ahdh, i need you to not have adhd.  name stuff with a little specificity.  its software not bullet points.
    started = Path.cwd()
    try:
        if args.C:
            os.chdir(args.C)
        args.pp = args.pp or st.chosen(os.environ, Path.cwd())
        lines = args.run(args)
    except (OSError, SyntaxError, st.StoreError, TreeError) as error:
        print(f"pedigree: {error}", file=sys.stderr)
        return 1
    finally:
        os.chdir(started)
    if lines:
        print("\n".join(lines))
    return 0
