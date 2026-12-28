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
import os
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from fancy_types.hashing import short_of
from . import store as st
from . import store_versioning as sv
from . import workbook as wb
from .python_files import PythonFilesError, read_python_files_at
from .scan import scan_python_files
from .state import Moved, Pedigree, closure, empty, observe

SHORT_DIGEST = 12


# ===================================================================
# Showing
# ===================================================================


def location_text(locations: Mapping[str, str], name: str) -> str:
    """A definition's file and line, relative to here, or the package's
    source ("pypi", "stdlib")."""
    source = locations.get(name, "")
    path, _, line = source.rpartition(":")
    if not path:
        return source
    return f"{os.path.relpath(path)}:{line}"


def source_locations(pedigree: Pedigree) -> dict[str, str]:
    return {name: f.get("source", "") for name, f in pedigree.domains.value.items()}


def short_digest(digest: str | None) -> str:
    return short_of(digest or "-", SHORT_DIGEST).ljust(SHORT_DIGEST)


def moved_reason(moved: Moved) -> str:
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
        f"{short_digest(moved.before)} -> {short_digest(moved.after)}  "
        f"{location_text(found, moved.name)}  {moved.name}  ({moved_reason(moved)})"
    )


def listing_lines(pedigree: Pedigree) -> list[str]:
    found = source_locations(pedigree)
    return [
        f"{short_digest(node.digest)}  {location_text(found, name)}  {name}"
        for name, node in sorted(pedigree.nodes.items())
    ]


def definition_lines(pp: Path, pedigree: Pedigree, name: str) -> list[str]:
    """A definition: its pedigree, tags, and each thing it pins."""
    node = pedigree.nodes[name]
    found = source_locations(pedigree)
    values = pedigree.domains.value
    lines = [
        f"{node.digest}  {location_text(found, name)}  {name}",
        f"  tags: {', '.join(sorted(st.current_tags(pp, node.digest))) or '-'}",
    ]
    for used, pin in sorted(node.depends.items()):
        kind = values.get(used, {}).get("kind", "?")
        lines.append(
            f"  {short_digest(pin)}  {kind:<8}  {location_text(found, used)}  {used}"
        )
    return lines


# ===================================================================
# Choosing
# ===================================================================


def is_name_under(name: str, pattern: str) -> bool:
    return name == pattern or name.startswith(f"{pattern}.")


def is_location_in(location: str, path: Path) -> bool:
    file = Path(location.rpartition(":")[0])
    return file.resolve().is_relative_to(path.resolve()) if location else False


def select_names(pedigree: Pedigree, patterns: Sequence[str]) -> list[str]:
    """The definitions a pattern chooses: a name and everything under it
    ("pkg.mod" takes "pkg.mod.f"), or, for a file or folder that exists,
    every definition in it. Every definition if there are no patterns."""
    names = sorted(pedigree.nodes)
    if not patterns:
        return names
    found = source_locations(pedigree)
    paths = [Path(p) for p in patterns if Path(p).exists()]
    return [
        n
        for n in names
        if any(is_name_under(n, p) for p in patterns)
        or any(is_location_in(found.get(n, ""), path) for path in paths)
    ]


def resolve_name(pedigree: Pedigree, text: str) -> str | None:
    """A name, or the name whose pedigree starts with `text`."""
    if text in pedigree.nodes:
        return text
    found = [n for n, node in pedigree.nodes.items() if node.digest.startswith(text)]
    return found[0] if len(found) == 1 else None


# ===================================================================
# Actions
# ===================================================================


def scan_pedigree(paths: Sequence[Path], at: str | None = None) -> Pedigree:
    """A fresh pedigree of the paths, in the work tree or at a revision."""
    pedigree = empty()
    observe(pedigree, scan_python_files(read_python_files_at(at, paths or ["."])))
    return pedigree


def pedigree_list(args) -> list[str]:
    return listing_lines(scan_pedigree(args.paths, args.at))


def split_revisions_and_paths(words: Sequence[str]) -> tuple[list[str], list[str]]:
    """Words that exist here are paths; the others are revisions."""
    paths = [w for w in words if Path(w).exists()]
    return [w for w in words if w not in paths], paths or ["."]


def pedigree_diff(args) -> list[str]:
    revs, paths = split_revisions_and_paths([args.old, *args.rest])
    if len(revs) > 2:
        raise PythonFilesError(f"at most two revisions, and no such paths: {revs[2:]}")
    pedigree = scan_pedigree(paths, revs[0])
    new = revs[1] if len(revs) > 1 else None
    moved = observe(pedigree, scan_python_files(read_python_files_at(new, paths)))
    found = source_locations(pedigree)
    return [moved_line(found, m) for m in moved] or ["unchanged"]


def pedigree_record(args) -> list[str]:
    """Records into the store; shows what moved since the last record (the
    first time, when everything is new, just how many)."""
    pedigree = st.load(args.pp)
    first = not pedigree.nodes
    moved = observe(
        pedigree, scan_python_files(read_python_files_at(args.at, args.paths or ["."]))
    )
    st.save(args.pp, pedigree)
    sv.commit_store(args.pp, f"record {len(moved)} moved", **st.stamp_now())
    if first:
        return [f"recorded: {len(pedigree.nodes)} definitions (the first record)"]
    found = source_locations(pedigree)
    return [moved_line(found, m) for m in moved] or ["unchanged"]


def pedigree_status(args) -> list[str]:
    """The store: where, how many definitions, and how many have each tag."""
    digests = st.read_digests(args.pp)
    counts: dict[str, int] = {}
    for digest in digests.values():
        for tag in st.current_tags(args.pp, digest):
            counts[tag] = counts.get(tag, 0) + 1
    kind = "a cit store" if sv.is_cit_store(args.pp) else "a folder"
    shown = os.path.relpath(args.pp)
    return [
        f"store: {shown} ({kind})",
        f"recorded: {len(digests)} definitions",
        *(f"{tag}: {n} of {len(digests)}" for tag, n in sorted(counts.items())),
    ]


def pedigree_show(args) -> list[str]:
    pedigree = st.load(args.pp)
    name = resolve_name(pedigree, args.name)
    if name is None:
        raise st.StoreError(f"no recorded definition {args.name!r} in {args.pp}")
    return definition_lines(args.pp, pedigree, name)


def pedigree_tag(args, value: bool) -> list[str]:
    """Adds an event for the tag to each chosen definition's pedigree."""
    st.check_tag(args.tag)
    pedigree = st.load(args.pp)
    if args.source or args.at:
        pedigree = scan_pedigree(args.source, args.at)
    chosen = select_names(pedigree, args.names)
    if args.reach:
        chosen = sorted(closure(pedigree, chosen))
    if not chosen:
        raise st.StoreError("nothing to tag (record first, or use --from)")
    note = args.note or (f"at {args.at}" if args.at else "")
    event = st.Event(args.tag, value, note=note, **st.stamp_now())
    count = st.add_event(args.pp, [pedigree.nodes[n].digest for n in chosen], event)
    verb = "tagged" if value else "untagged"
    sv.commit_store(args.pp, f"{verb} {args.tag}: {count}", **st.stamp_now())
    return [f"{verb}: {args.tag} on {count} pedigrees ({len(chosen)} definitions)"]


def pedigree_find(args) -> list[str]:
    st.check_tag(args.tag)
    pedigree = st.load(args.pp)
    found = source_locations(pedigree)
    digests = {name: node.digest for name, node in pedigree.nodes.items()}
    return [
        f"{short_digest(digests[name])}  {location_text(found, name)}  {name}"
        for name in st.names_with_tag(args.pp, digests, args.tag)
    ]


def pedigree_generate_workbook(args) -> list[str]:
    """The recorded definitions (or those chosen) and their tags, as CSV."""
    pedigree = st.load(args.pp)
    values = pedigree.domains.value
    kinds = {n: f.get("kind", "") for n, f in values.items()}
    found = source_locations(pedigree)
    wheres = {n: location_text(found, n) for n in pedigree.nodes}
    digests = {n: node.digest for n, node in pedigree.nodes.items()}
    rows = wb.rows_of(
        args.pp, select_names(pedigree, args.names), digests, kinds, wheres
    )
    text = wb.write(rows)
    if args.out:
        args.out.write_text(text)
        return [f"wrote: {args.out} ({len(rows)} definitions)"]
    sys.stdout.write(text)
    return []


def pedigree_ingest_workbook(args) -> list[str]:
    """Reads a workbook back: each changed cell becomes an event."""
    rows = wb.read(args.file.read_text())
    edits = wb.edits(args.pp, rows)
    digests = st.read_digests(args.pp)
    lines = [
        f"{'tag' if e.value else 'untag'} {e.tag}  {e.name}  {short_digest(e.pedigree)}"
        + (f"  ({e.note})" if e.note else "")
        for e in edits
    ]
    old = wb.stale([r for r in rows if r.name in {e.name for e in edits}], digests)
    if old:
        lines.append(f"note: {len(old)} of these rows are for older code than recorded")
    if args.check:
        return lines or ["no changes"]
    count = wb.apply(args.pp, edits, **st.stamp_now())
    if count:
        sv.commit_store(
            args.pp, f"ingest {args.file.name}: {count} events", **st.stamp_now()
        )
    return [*lines, f"ingested: {count} events from {args.file}"]


def pedigree_init(args) -> list[str]:
    return [sv.init_store(args.pp, **st.stamp_now())]


def pedigree_store_path(args) -> list[str]:
    return [str(args.pp)]


# ===================================================================
# Parsing
# ===================================================================


def build_parser() -> argparse.ArgumentParser:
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
        ("list", pedigree_list, "every definition and its pedigree"),
        ("record", pedigree_record, "save into the store; show what moved"),
    ):
        sub = action(name, run, help)
        sub.add_argument("paths", **paths)
        sub.add_argument("--at", **at)
    sub = action("diff", pedigree_diff, "what moved between revisions")
    sub.add_argument("old", help="a revision")
    sub.add_argument(
        "rest", nargs="*", help="another revision (default: the work tree); paths"
    )
    action("show", pedigree_show, "one definition: tags and pins").add_argument(
        "name", help="a name, or the start of a pedigree"
    )
    for name, value in (("tag", True), ("untag", False)):
        sub = action(name, lambda a, v=value: pedigree_tag(a, v), f"{name} definitions")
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
    action("find", pedigree_find, "recorded definitions with a tag").add_argument("tag")
    action("status", pedigree_status, "the store: definitions, and counts of each tag")
    sub = action(
        "workbook", pedigree_generate_workbook, "tags as CSV, to edit and ingest"
    )
    sub.add_argument("names", nargs="*", help="names, prefixes, or paths (all)")
    sub.add_argument("--out", type=Path, help="write here, not to stdout")
    sub = action("ingest", pedigree_ingest_workbook, "read an edited workbook back")
    sub.add_argument("file", type=Path)
    sub.add_argument("--check", action="store_true", help="show, don't apply")
    action("init", pedigree_init, "make the store a cit store")
    action("path", pedigree_store_path, "where the store is")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    initial_cwd = Path.cwd()
    try:
        if args.C:
            os.chdir(args.C)
        args.pp = args.pp or st.choose_store(os.environ, Path.cwd())
        lines = args.run(args)
    except (OSError, SyntaxError, st.StoreError, PythonFilesError) as error:
        print(f"pedigree: {error}", file=sys.stderr)
        return 1
    finally:
        os.chdir(initial_cwd)
    if lines:
        print("\n".join(lines))
    return 0
