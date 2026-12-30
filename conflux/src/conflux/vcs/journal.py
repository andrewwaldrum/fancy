"""The journal: every cc command run in a repository, and undo.

The repository's state (HEAD, refs, index, config, and work tree) is saved
as a `state` object. The journal is a `Versioned` whose edits are records
and whose states are state ids:

    command   a cc command line, as run: its arguments, directory, author,
              time, and whether it succeeded
    outside   what changed between commands without cc (edited files, or
              refs a push from elsewhere moved)
    undo      cancels an earlier record (undoing an undo redoes it)

Each record that ran is written with its result, the state it left, so the
journal's value is the repository's state without running anything again.
Undoing record N writes an undo record and replays: records before N reuse
their results, N is skipped, and each later record runs again on the state
it now meets, unless it already ran on that same state. A commit left with
nothing to commit (its changes were the ones undone) is skipped; any other
command that would now fail makes the undo refuse.

Commands are re-run through an executor the command line supplies. Remote
commands don't contact the remote again: fetch and push re-apply the ref
changes they made, and pull and sync re-apply their fetch and then merge
(or reconcile) again.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from fancy_types.change import Change, Hash
from fancy_types.versioned import Memo, Versioned

from .commands import NothingToCommit, delete_work_file, write_work_file
from .objects import (
    Id,
    load_blob,
    read_kind,
    save_blob,
    save_value,
)
from .repo import (
    Repo,
    RepoError,
    delete_ref,
    is_bare,
    list_refs,
    read_config,
    read_index,
    read_work,
    replica_of,
    work_files,
    write_config,
    write_index,
    write_ref,
)

StateId = Id
"""The id of a saved repository state."""

Patch = dict[str, Any]
"""Changes to a state: {"head": text, section: {key: new value or None}}."""

RecordKind = Literal["command", "outside", "undo"]

SECTIONS = ("refs", "index", "config", "work")

LEGACY_EFFECTS = {
    **dict.fromkeys(
        ["status", "log", "show", "diff", "instance", "history", "verify"]
        + ["cat-file", "journal", "serve", "blame", "config"],
        "reads",
    ),
    **dict.fromkeys(["fetch", "push"], "refs"),
    **dict.fromkeys(["pull", "sync"], "remote"),
}
"""Effects of commands recorded before records carried their own (see
Record.effect); anything else wrote."""

LEGACY_LISTERS = frozenset({"branch", "tag", "remote", "domain"})
"""Commands that, in those old records, only listed when given nothing but
flags."""


class UndoError(RepoError):
    """An undo can't be carried out; nothing was changed."""


# ===================================================================
# Repository states
# ===================================================================


@dataclass(frozen=True)
class RepoState:
    """Everything a command can change, apart from stored objects.

    Attributes:
        head: HEAD's text: "ref: refs/heads/<branch>" or a commit id.
        refs: Every ref under refs/, as "heads/main" -> commit id.
        index: The staged files: path -> blob id.
        config: The repository config.
        work: The work tree's files that aren't ignored: path -> blob id.
    """

    head: str
    refs: dict[str, Id]
    index: dict[str, Id]
    config: dict[str, Any]
    work: dict[str, Id]


def capture(repo: Repo) -> RepoState:
    """Reads the repository's current state, storing its work files' blobs
    so the state can be restored later."""
    work = {} if is_bare(repo) else read_work(repo)
    return RepoState(
        head=(repo.dir / "HEAD").read_text().strip(),
        refs=list_refs(repo, "refs"),
        index=read_index(repo),
        config=read_config(repo),
        work={path: save_blob(repo.objects, data) for path, data in work.items()},
    )


def save_state(repo: Repo, state: RepoState) -> StateId:
    return save_value(repo.objects, asdict(state), "state")


def load_state(repo: Repo, sid: StateId) -> RepoState:
    return RepoState(**json.loads(read_kind(repo.objects, sid, "state")))


def materialize(repo: Repo, state: RepoState) -> None:
    """Makes the repository match `state`. Ignored files are left alone."""
    (repo.dir / "HEAD").write_text(state.head + "\n")
    write_config(repo, state.config)
    write_index(repo, state.index)
    current = list_refs(repo, "refs")
    for ref in sorted(current.keys() - state.refs.keys()):
        delete_ref(repo, f"refs/{ref}")
    for ref, oid in state.refs.items():
        if current.get(ref) != oid:
            write_ref(repo, f"refs/{ref}", oid)
    if state.config.get("bare"):
        return
    work = work_files(repo)
    for path in sorted(work.keys() - state.work.keys()):
        delete_work_file(repo, path)
    for path, blob in sorted(state.work.items()):
        if work.get(path) != blob:
            write_work_file(repo, path, load_blob(repo.objects, blob))


# ===================================================================
# Patches
# ===================================================================


def section_diff(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    return {
        k: new.get(k)
        for k in sorted(old.keys() | new.keys())
        if old.get(k) != new.get(k)
    }


def diff_states(old: RepoState, new: RepoState) -> Patch:
    """The patch that turns `old` into `new`."""
    patch: Patch = {"head": new.head} if old.head != new.head else {}
    sections = {s: section_diff(getattr(old, s), getattr(new, s)) for s in SECTIONS}
    return patch | {s: d for s, d in sections.items() if d}


def patch_section(
    values: Mapping[str, Any], changes: Mapping[str, Any]
) -> dict[str, Any]:
    kept = {k: v for k, v in values.items() if k not in changes}
    return kept | {k: v for k, v in changes.items() if v is not None}


def patched(state: RepoState, patch: Patch) -> RepoState:
    """Applies a patch to a state."""
    sections = {s: patch_section(getattr(state, s), patch.get(s, {})) for s in SECTIONS}
    return RepoState(head=patch.get("head", state.head), **sections)


def remote_refs_patch(before: RepoState, after: RepoState) -> Patch:
    """The changes to refs outside refs/heads: what fetch and push record."""
    changed = section_diff(before.refs, after.refs)
    refs = {k: v for k, v in changed.items() if not k.startswith("heads/")}
    return {"refs": refs} if refs else {}


# ===================================================================
# Records
# ===================================================================


@dataclass(frozen=True)
class Record:
    """One journal entry.

    Attributes:
        kind: "command", "outside", or "undo".
        time: When it was written, in seconds.
        author: Who wrote it.
        argv: A command's arguments, from the command name on.
        cwd: The directory a command ran in, relative to the work tree.
        ok: Whether a command succeeded. Failed commands replay as no-ops.
        patch: For "outside", what changed; for remote commands, the refs
            they changed.
        target: For "undo", the hash of the record it cancels.
        effect: For a command, how it replays: "reads" (skipped),
            "writes" (run again), "refs" (its recorded ref changes are
            re-applied; it isn't run), or "remote" (its recorded refs are
            re-applied, then it runs without contacting the remote). See
            plugin.py.
    """

    kind: RecordKind
    time: int
    author: str
    argv: list[str] = field(default_factory=list)
    cwd: str = ""
    ok: bool = True
    patch: Patch = field(default_factory=dict)
    target: Hash | None = None
    effect: str | None = None


def encode_record(record: Record) -> bytes:
    return json.dumps(asdict(record), sort_keys=True, separators=(",", ":")).encode()


def decode_record(payload: bytes) -> Record:
    return Record(**json.loads(payload))


def effect_of(record: Record) -> str:
    """How a command record replays: its recorded effect, or for old
    records, the effect its command had then."""
    if record.effect is not None:
        return record.effect
    name, rest = record.argv[0], record.argv[1:]
    if name in LEGACY_LISTERS and all(a.startswith("-") for a in rest):
        return "reads"
    return LEGACY_EFFECTS.get(name, "writes")


def changes_nothing(record: Record) -> bool:
    """Checks whether a record can never change a state: a failed or
    read-only command, or a listing like a bare `branch`."""
    if record.kind != "command":
        return False
    return not record.ok or effect_of(record) == "reads"


def undo_target(record: Record) -> Hash | None:
    return record.target if record.kind == "undo" else None


def describe_patch(patch: Patch) -> str:
    parts = [*patch.get("work", {}), *(f"refs/{r}" for r in patch.get("refs", {}))]
    parts += [s for s in ("index", "config") if s in patch]
    parts += ["HEAD"] if "head" in patch else []
    shown = ", ".join(parts[:4]) + (
        f", +{len(parts) - 4} more" if len(parts) > 4 else ""
    )
    return f"changed outside cc: {shown}"


def describe(record: Record, numbers: Mapping[Hash, int] | None = None) -> str:
    """A one-line description of a record. `numbers` names undo targets."""
    if record.kind == "outside":
        return describe_patch(record.patch)
    if record.kind == "undo":
        target = (numbers or {}).get(record.target or "")
        return f"undo {target if target is not None else record.target}"
    line = " ".join(shlex.quote(a) for a in record.argv)
    return line if record.ok else f"{line}  (failed)"


# ===================================================================
# The journal
# ===================================================================

Executor = Callable[[Repo, Record], None]
"""Runs a recorded command against the repository on disk."""

JOURNAL = "journal.json"


@dataclass
class Journal:
    """A repository's journal.

    Attributes:
        repo: The repository.
        base: The state the journal starts from.
        created: The command that created the repository, if recorded.
        log: The records, over state ids.
    """

    repo: Repo
    base: StateId
    created: Record | None
    log: Versioned[StateId, Record]


def step(repo: Repo, execute: Executor, sid: StateId, record: Record) -> StateId:
    """The state after one record. Commands that run are executed on disk."""
    if record.kind == "outside":
        return save_state(repo, patched(load_state(repo, sid), record.patch))
    if record.kind != "command" or changes_nothing(record):
        return sid
    state = patched(load_state(repo, sid), record.patch)
    if effect_of(record) == "refs":
        return save_state(repo, state)
    materialize(repo, state)
    try:
        execute(repo, record)
    except NothingToCommit:
        return sid if state == load_state(repo, sid) else save_state(repo, state)
    except RepoError as error:
        raise UndoError(f"`{describe(record)}` would now fail: {error}") from None
    return save_state(repo, capture(repo))


def state_key(sid: StateId) -> StateId:
    """A state id is its own memo key: equal ids, equal states."""
    return sid


def new_log(
    repo: Repo,
    base: StateId,
    execute: Executor,
    changes: list[Change] = (),
    results: Mapping | None = None,
) -> Versioned[StateId, Record]:
    log = Versioned(
        base,
        encode=encode_record,
        decode=decode_record,
        apply=lambda sid, record: step(repo, execute, sid, record),
        undoes=undo_target,
        memo=Memo(key=state_key, results=dict(results or {})),
    )
    log.merge_changes(changes)
    return log


def save_journal(journal: Journal) -> None:
    data = {
        "base": journal.base,
        "created": asdict(journal.created) if journal.created else None,
        "changes": [
            [c.clock, c.replica, c.payload.decode()] for c in journal.log.changes()
        ],
        "results": sorted(
            [before, hash, after]
            for (before, hash), after in journal.log.memo.results.items()
        ),
    }
    path = journal.repo.dir / JOURNAL
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=0) + "\n")
    tmp.replace(path)


def start_journal(repo: Repo, created: Record | None, execute: Executor) -> Journal:
    """Starts a journal from the repository's current state."""
    base = save_state(repo, capture(repo))
    journal = Journal(repo, base, created, new_log(repo, base, execute))
    save_journal(journal)
    return journal


def open_journal(repo: Repo, execute: Executor) -> Journal:
    """Loads the journal, starting one if the repository has none yet."""
    path = repo.dir / JOURNAL
    if not path.is_file():
        return start_journal(repo, None, execute)
    data = json.loads(path.read_text())
    changes = [Change(c, r, p.encode()) for c, r, p in data["changes"]]
    results = {(before, hash): after for before, hash, after in data["results"]}
    log = new_log(repo, data["base"], execute, changes, results)
    created = Record(**data["created"]) if data["created"] else None
    return Journal(repo, data["base"], created, log)


def catch_up(journal: Journal, author: str, time: int) -> RepoState:
    """Records what changed outside cc since the last record. Returns the
    current state."""
    repo = journal.repo
    current = capture(repo)
    before = journal.log.value
    patch = diff_states(load_state(repo, before), current)
    if patch:
        change = journal.log.write_edit(
            Record("outside", time, author, patch=patch), replica=replica_of(repo)
        )
        journal.log.memo.remember_result(before, change, save_state(repo, current))
        save_journal(journal)
    return current


def record_command(
    journal: Journal, record: Record, before: RepoState, run: Callable[[], None]
) -> None:
    """Runs a command and records it with the state it leaves, even if it
    fails (the error is raised again)."""
    ok = False
    try:
        run()
        ok = True
    finally:
        repo = journal.repo
        after = capture(repo)
        remote = effect_of(record) in ("refs", "remote")
        patch = remote_refs_patch(before, after) if remote else {}
        was = journal.log.value
        change = journal.log.write_edit(
            replace(record, ok=ok, patch=patch), replica=replica_of(repo)
        )
        journal.log.memo.remember_result(was, change, save_state(repo, after))
        save_journal(journal)


# ===================================================================
# Listing and undo
# ===================================================================


@dataclass(frozen=True)
class Entry:
    """One numbered line of the journal.

    Attributes:
        number: Its number, from 1, in the order records apply.
        hash: The record's change hash.
        record: The record.
        undone_by: The number of the undo cancelling it, if any.
    """

    number: int
    hash: Hash
    record: Record
    undone_by: int | None


def entries(journal: Journal) -> list[Entry]:
    """Every record, numbered, with what undid it."""
    changes = journal.log.changes()
    numbers = {c.hash(): n for n, c in enumerate(changes, 1)}
    records = {c.hash(): decode_record(c.payload) for c in changes}
    undone = journal.log.undone_hashes()
    undone_by = {
        r.target: numbers[d]
        for d, r in records.items()
        if r.kind == "undo" and d not in undone
    }
    return [
        Entry(numbers[d], d, r, undone_by.get(d) if d in undone else None)
        for d, r in records.items()
    ]


def last_command(journal: Journal) -> Entry:
    """The latest command in effect that changed the state.

    Raises:
        UndoError: If there's none.
    """
    by_hash = {e.hash: e for e in entries(journal)}
    for change, before, after in reversed(journal.log.trace_changes()):
        entry = by_hash[change.hash()]
        if entry.record.kind == "command" and before != after:
            return entry
    raise UndoError("nothing to undo")


def pick(journal: Journal, number: int | None) -> Entry:
    """The entry to undo: `number`, or the last command.

    Raises:
        UndoError: If the number is out of range or already undone.
    """
    if number is None:
        return last_command(journal)
    listed = entries(journal)
    if not 1 <= number <= len(listed):
        raise UndoError(f"no journal entry {number} (there are {len(listed)})")
    entry = listed[number - 1]
    if entry.undone_by is not None:
        raise UndoError(f"{number} is already undone (by {entry.undone_by})")
    if changes_nothing(entry.record):
        raise UndoError(f"{number} ({describe(entry.record)}) changed nothing")
    return entry


@dataclass(frozen=True)
class UndoResult:
    """What an undo did.

    Attributes:
        undone: The entry it cancelled.
        rerun: The commands that ran again, in order.
    """

    undone: Entry
    rerun: list[Record]


def undo(
    journal: Journal,
    number: int | None,
    *,
    author: str,
    time: int,
    execute: Executor,
) -> UndoResult:
    """Cancels a journal entry and replays everything after it.

    The repository goes back to the state before the entry, then every
    later entry applies again: commands re-run on the state they now meet.
    If one would fail, the repository is put back as it was and nothing is
    recorded.

    Args:
        journal: The journal, caught up with the repository.
        number: The entry to undo; None for the last command that changed
            anything.
        author: Who is undoing.
        time: When.
        execute: Runs a recorded command.

    Raises:
        UndoError: If there's nothing to undo or a replay fails.
    """
    repo = journal.repo
    target = pick(journal, number)
    before = load_state(repo, journal.log.value)
    rerun: list[Record] = []

    def counting(repo: Repo, record: Record) -> None:
        rerun.append(record)
        execute(repo, record)

    trial = new_log(
        repo, journal.base, counting, journal.log.changes(), journal.log.memo.results
    )
    trial.write_edit(
        Record("undo", time, author, target=target.hash), replica=replica_of(repo)
    )
    try:
        final = trial.value
    except Exception:
        materialize(repo, before)
        raise
    materialize(repo, load_state(repo, final))
    journal.log = new_log(
        repo, journal.base, execute, trial.changes(), trial.memo.results
    )
    save_journal(journal)
    return UndoResult(target, rerun)
