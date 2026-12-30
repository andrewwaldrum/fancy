"""Looking inside: instance, history, verify, cat-file. All read only."""

from __future__ import annotations

import json
import sys

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs.plugin import CliError, Command, Context, short
from fancy_data_store.files import touched
from fancy_data_store.objects import find_prefix, read_object
from fancy_types.change import Change
from fancy_types.hashing import short_of


def rev_option(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")


def run_instance(ctx: Context) -> None:
    info = cmd.instance_info(ctx.repo, ctx.args.rev)
    print(f"instance {info.instance}")
    print(f"reached by {len(info.paths)} commit(s):")
    for oid, commit, n in info.paths:
        subject = commit.subject
        print(f"  {short(oid)}  {n:>4} changes  {subject}")
    print(f"minimal history: {info.minimal} changes")


def run_history(ctx: Context) -> None:
    for oid, change in cmd.changes_of(ctx.repo, ctx.args.rev, minimal=ctx.args.minimal):
        paths = ", ".join(sorted(touched(change)))
        print(f"{short_of(oid)}  clock {change.clock:<4} {change.replica}  {paths}")


def history_options(p) -> None:
    rev_option(p)
    p.add_argument(
        "--minimal", action="store_true", help="only the changes the files need"
    )


def run_verify(ctx: Context) -> None:
    recorded, rebuilt = cmd.verify(ctx.repo, ctx.args.rev)
    if recorded != rebuilt:
        raise CliError(
            f"history builds instance {short_of(rebuilt)}, "
            f"but the commit records {short_of(recorded)}"
        )
    print(f"ok: history builds instance {short_of(recorded)}")


def run_cat_file(ctx: Context) -> None:
    objects = ctx.repo.objects
    found = find_prefix(objects, ctx.args.id)
    if len(found) != 1:
        raise CliError(f"{'ambiguous' if found else 'unknown'} object: {ctx.args.id}")
    kind, body = read_object(objects, found[0])
    if kind == "blob":
        sys.stdout.buffer.write(body)
        sys.stdout.flush()
        return
    if kind == "change":
        change = Change.of_body(body)
        data = {
            "clock": change.clock,
            "replica": change.replica,
            "covers": list(change.covers),
            "payload": json.loads(change.payload),
        }
    else:
        data = json.loads(body)
    print(f"{kind} {found[0]}")
    print(json.dumps(data, indent=2, sort_keys=True))


REV = {"rev": comp.revisions}

COMMANDS = [
    Command(
        "instance",
        "show an instance and the histories that reach it",
        run_instance,
        rev_option,
        effect="reads",
        complete=REV,
    ),
    Command(
        "history",
        "list the changes behind a revision, in apply order",
        run_history,
        history_options,
        effect="reads",
        complete=REV,
    ),
    Command(
        "verify",
        "check that a revision's history builds its instance",
        run_verify,
        rev_option,
        effect="reads",
        complete=REV,
    ),
    Command(
        "cat-file",
        "print a stored object",
        run_cat_file,
        lambda p: p.add_argument("id"),
        effect="reads",
    ),
]
