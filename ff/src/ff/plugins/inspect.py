"""Looking inside: instance, history, verify, cat-file. All read only."""

from __future__ import annotations

import json

from fancy_data_store.files import touched
from fancy_data_store.objects import find_prefix, read_object
from fancy_types.change import Change
from fancy_types.hashing import short_of

from ff import commands as cmd
from ff import completers as comp
from ff.plugin import CliError, Command, Context, Lines, Result, short


def rev_option(p) -> None:
    p.add_argument("rev", nargs="?", default="HEAD")


def run_instance(ctx: Context) -> Result:
    info = cmd.instance_info(ctx.repo, ctx.args.rev)
    return {
        "instance": info.instance,
        "commits": [{"commit": oid, "changes": n, "subject": c.subject} for oid, c, n in info.paths],
        "minimal": info.minimal,
    }


def instance_lines(r: dict) -> list[str]:
    return [
        f"instance {r['instance']}",
        f"reached by {len(r['commits'])} commit(s):",
        *(f"  {short(c['commit'])}  {c['changes']:>4} changes  {c['subject']}" for c in r["commits"]),
        f"minimal history: {r['minimal']} changes",
    ]


def run_history(ctx: Context) -> Result:
    return [
        {"change": oid, "clock": change.clock, "replica": change.replica, "paths": sorted(touched(change))}
        for oid, change in cmd.changes_of(ctx.repo, ctx.args.rev, minimal=ctx.args.minimal)
    ]


def history_lines(changes: list) -> list[str]:
    return [
        f"{short_of(c['change'])}  clock {c['clock']:<4} {c['replica']}  {', '.join(c['paths'])}"
        for c in changes
    ]


def history_options(p) -> None:
    rev_option(p)
    p.add_argument("--minimal", action="store_true", help="only the changes the files need")


def run_verify(ctx: Context) -> Result:
    recorded, rebuilt = cmd.verify(ctx.repo, ctx.args.rev)
    if recorded != rebuilt:
        raise CliError(f"history builds instance {short_of(rebuilt)}, but the commit records {short_of(recorded)}")
    return {"ok": True, "instance": recorded}


def run_cat_file(ctx: Context) -> Result:
    objects = ctx.repo.objects
    found = find_prefix(objects, ctx.args.id)
    if len(found) != 1:
        raise CliError(f"{'ambiguous' if found else 'unknown'} object: {ctx.args.id}")
    kind, body = read_object(objects, found[0])
    if kind == "blob":
        return {"kind": kind, "id": found[0], "body": body}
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
    return {"kind": kind, "id": found[0], "data": data}


def cat_file_lines(r: dict) -> Lines:
    """A blob as its bytes; any other object as its kind and JSON."""
    if r["kind"] == "blob":
        return r["body"]
    return [f"{r['kind']} {r['id']}", *json.dumps(r["data"], indent=2, sort_keys=True).splitlines()]


REV = {"rev": comp.revisions}

COMMANDS = [
    Command(
        "instance",
        "show an instance and the histories that reach it",
        run_instance,
        rev_option,
        human_lines=instance_lines,
        script_lines=lambda r: [r["instance"]],
        effect="reads",
        complete=REV,
    ),
    Command(
        "history",
        "list the changes behind a revision, in apply order",
        run_history,
        history_options,
        human_lines=history_lines,
        script_lines=lambda changes: [c["change"] for c in changes],
        effect="reads",
        complete=REV,
    ),
    Command(
        "verify",
        "check that a revision's history builds its instance",
        run_verify,
        rev_option,
        human_lines=lambda r: [f"ok: history builds instance {short_of(r['instance'])}"],
        script_lines=lambda r: [r["instance"]],
        effect="reads",
        complete=REV,
    ),
    Command(
        "cat-file",
        "print a stored object",
        run_cat_file,
        lambda p: p.add_argument("id"),
        human_lines=cat_file_lines,
        effect="reads",
    ),
]
