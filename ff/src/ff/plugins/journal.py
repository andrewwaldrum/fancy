"""The journal: `ff journal` lists every command run here, and `ff undo`
takes one back and replays the ones after it."""

from __future__ import annotations

from ff import journal as jr
from ff.cli import execute
from ff.plugin import Command, Context, Result, format_time

# region journal


def entry_of(entry: jr.Entry, numbers: dict[str, int]) -> dict:
    record = entry.record
    return {
        "number": entry.number,
        "time": record.time,
        "author": record.author,
        "text": jr.describe(record, numbers),
        "undone_by": entry.undone_by,
    }


def run_journal(ctx: Context) -> Result:
    journal = jr.open_journal(ctx.repo, execute)
    listed = jr.entries(journal)
    numbers = {e.hash: e.number for e in listed}
    count = ctx.args.max_count
    shown = listed[-count:] if count else listed
    created = (
        [jr.Entry(0, "", journal.created, None)] if journal.created is not None else []
    )
    return [entry_of(e, numbers) for e in [*created, *shown]]


def journal_line(e: dict) -> str:
    mark = "x" if e["undone_by"] is not None else " "
    note = f"  (undone by {e['undone_by']})" if e["undone_by"] is not None else ""
    when = format_time(e["time"])[:-4]
    return f"{e['number']:>4}{mark} {when}  {e['author']:<10} {e['text']}{note}"


# endregion

# region undo


def run_undo(ctx: Context) -> Result:
    journal = jr.open_journal(ctx.repo, execute)
    result = jr.undo(
        journal, ctx.args.number, author=ctx.author, time=ctx.time, execute=execute
    )
    numbers = {e.hash: e.number for e in jr.entries(journal)}
    entry = result.undone
    shown = {"number": entry.number, "rerun": [jr.describe(r) for r in result.rerun]}
    if entry.record.kind == "undo":
        target = numbers[entry.record.target]
        redone = jr.describe(jr.entries(journal)[target - 1].record, numbers)
        return {**shown, "redid": target, "text": redone}
    return {**shown, "undid": entry.number, "text": jr.describe(entry.record, numbers)}


def undo_lines(r: dict) -> list[str]:
    if "redid" in r:
        head = f"Redid {r['redid']}: {r['text']} (by undoing {r['number']})"
    else:
        head = f"Undid {r['undid']}: {r['text']}"
    return [head, *(f"  re-ran: {text}" for text in r["rerun"])]


def journal_numbers(c) -> list[str]:
    if c.repo is None:
        return []
    return [str(e.number) for e in jr.entries(jr.open_journal(c.repo, execute))]


# endregion

COMMANDS = [
    Command(
        "journal",
        "list every command run here, numbered",
        run_journal,
        lambda p: p.add_argument("-n", "--max-count", type=int, default=None),
        human_lines=lambda entries: [journal_line(e) for e in entries],
        script_lines=lambda entries: [f"{e['number']} {e['text']}" for e in entries],
        effect="reads",
    ),
    Command(
        "undo",
        "undo a command (default: the last that changed anything) and replay the ones after it",
        run_undo,
        lambda p: p.add_argument(
            "number", nargs="?", type=int, help="journal entry to undo"
        ),
        human_lines=undo_lines,
        script_lines=lambda r: [str(r.get("undid", r.get("redid")))],
        journaling="self",
        complete={"number": journal_numbers},
    ),
]
