"""The `ff` command line: the core that plugins plug into.

Run `ff -h` for the commands, or `ff <command> -h` for one. `-C DIR` runs
as if started in DIR. The author and time of new commits come from the
FF_AUTHOR and FF_TIME environment variables when set.

Every command but `plugin` is a plugin (see plugin.py and registry.py):
the core finds them, builds the parser from their options, opens the
repository, takes its lock, records each command in the journal (see
journal.py) with the effect the command declares, so `ff undo` can replay
it later, and prints the command's result in the output mode:
`--outmode=human|ff|json|script` (anywhere before `--`), else FFOUTMODE,
else human (see OutMode in plugin.py). In json mode errors are a result
too, `{"errors": [...]}` on stdout; in the others they go to stderr.

A command can take piped input for one argument (`Command.piped`): with
nothing given for it and stdin not a terminal, each line piped in is an
item, so `ff modified | ff add` stages what `ff modified` lists.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import getpass
import io
import json
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from fancy_data_store.objects import MissingObject

from . import journal as jr
from . import registry as reg
from .complete import OUT_MODE_OPTION, complete, global_prefix
from .plugin import (
    DEFAULT_OUT_MODE,
    OUT_MODE_VARIABLE,
    OUT_MODES,
    CliError,
    Command,
    Context,
    Lines,
    OutMode,
    Result,
    require,
)
from .registry import Registry, Source
from .repo import (
    Repo,
    RepoError,
    locked,
    open_repo,
    read_config,
    write_config,
)

# ===================================================================
# Who and when
# ===================================================================


def author_of(repo: Repo | None) -> str:
    return (
        os.environ.get("FF_AUTHOR")
        or (read_config(repo).get("user") if repo else None)
        or getpass.getuser()
    )


def now() -> int:
    return int(os.environ.get("FF_TIME") or time.time())


def find_repo(cwd: Path) -> Repo | None:
    try:
        return open_repo(cwd)
    except RepoError:
        return None


# ===================================================================
# Plugins and completion
# ===================================================================

PLUGIN_USAGE = "usage: ff plugin [list] | ff plugin add|rm SOURCE [--user]"


def plugin_list(registry: Registry) -> Result:
    commands = [
        {"name": name, "scope": loaded.scope, "origin": loaded.origin, "replaces": loaded.replaces}
        for name, loaded in registry.commands.items()
    ]
    return {"commands": commands, "problems": list(registry.problems)}


def plugin_lines(r: Result) -> list[str]:
    if "commands" not in r:
        return [f"{'Added' if r['added'] else 'Removed'} plugin {r['spec']} ({r['config']})"]
    lines = []
    for c in r["commands"]:
        origin = "" if c["scope"] in ("core", "builtin") else f"  {c['origin']}"
        replaces = f"  (replaces {c['replaces']})" if c["replaces"] else ""
        lines.append(f"{c['name']:<12} {c['scope']:<8}{origin}{replaces}")
    return lines + [f"problem: {p}" for p in r["problems"]]


def stored_spec(spec: str, cwd: Path, base: Path) -> str:
    """A plugin entry as stored: a path relative to `base` when it's inside,
    otherwise absolute; a module name as given."""
    if not reg.is_path(spec):
        return spec
    path = (cwd / Path(spec).expanduser()).resolve()
    try:
        return path.relative_to(base.resolve()).as_posix()
    except ValueError:
        return str(path)


def edit_plugins(config: dict, spec: str, adding: bool) -> dict:
    listed = reg.specs(config)
    if adding and spec in listed:
        raise CliError(f"{spec} is already listed")
    if not adding and spec not in listed:
        raise CliError(f"{spec} isn't listed (see ff plugin)")
    kept = [*listed, spec] if adding else [s for s in listed if s != spec]
    return {**config, "plugins": kept}


def run_plugin(ctx: Context) -> Result:
    a = ctx.args
    repo = find_repo(ctx.cwd)
    if a.action in (None, "list"):
        return plugin_list(reg.load(repo, CORE, fresh=True))
    require(a.source is not None, PLUGIN_USAGE)
    adding = a.action == "add"
    if a.user:
        base = reg.user_config_path().parent
        spec = stored_spec(a.source, ctx.cwd, base)
        check_plugin(Source("user", spec, base), adding)
        reg.write_user_config(edit_plugins(reg.read_user_config(), spec, adding))
        where = str(reg.user_config_path())
    else:
        if repo is None:
            raise CliError("not in a repository (use --user for every repository)")
        spec = stored_spec(a.source, ctx.cwd, repo.root)
        check_plugin(Source("project", spec, repo.root), adding)
        with locked(repo):
            write_config(repo, edit_plugins(read_config(repo), spec, adding))
        where = f"{repo.dir / 'config.json'}"
    return {"added": adding, "spec": spec, "config": where}


def check_plugin(source: Source, adding: bool) -> None:
    """Refuses to add a plugin that doesn't load."""
    if not adding:
        return
    commands, problems = reg.load_source(source)
    if problems:
        raise CliError("not added: " + "; ".join(problems))
    if not commands:
        raise CliError(f"not added: {source.spec} has no commands")


def plugin_options(p) -> None:
    p.add_argument("action", nargs="?", choices=["list", "add", "rm"])
    p.add_argument("source", nargs="?", help="a module name, .py file, or folder")
    p.add_argument(
        "--user", action="store_true", help="the user's config, not the repository's"
    )


def plugin_sources(c) -> list[str]:
    if c.words[1:2] == ("rm",):
        project = reg.specs(read_config(c.repo)) if c.repo else []
        return project + reg.specs(reg.read_user_config())
    if c.words[1:2] == ("add",):
        from .completers import paths

        return paths(c)
    return []


CORE = [
    Command(
        "plugin",
        "list the commands and where they come from; add or remove plugins",
        run_plugin,
        plugin_options,
        human_lines=plugin_lines,
        script_lines=lambda r: [c["name"] for c in r["commands"]],
        needs_repo=False,
        complete={"source": plugin_sources},
    ),
]
"""The commands the core keeps: `plugin`, so plugins can always be fixed.
Every other command is a plugin."""

FIRST = ("init", "clone")


# ===================================================================
# Output modes
# ===================================================================


def check_out_mode(text: str, where: str) -> OutMode:
    """The mode `text` names.

    Raises:
        CliError: If it names none.
    """
    if text not in OUT_MODES:
        raise CliError(f"unknown output mode {text!r} in {where} (use {', '.join(OUT_MODES)})")
    return text  # type: ignore[return-value]


def split_out_mode(argv: list[str]) -> tuple[str | None, list[str]]:
    """The last `--outmode=MODE` or `--outmode MODE` before `--`, and argv
    without them (so the journal never records how output was shown).

    Raises:
        CliError: If `--outmode` has no value.
    """
    named, rest, words = None, [], list(argv)
    while words:
        word = words.pop(0)
        if word == "--":
            rest += [word, *words]
            break
        if word.startswith(OUT_MODE_OPTION + "="):
            named = word.split("=", 1)[1]
        elif word == OUT_MODE_OPTION:
            if not words:
                raise CliError(f"{OUT_MODE_OPTION} needs a mode ({', '.join(OUT_MODES)})")
            named = words.pop(0)
        else:
            rest.append(word)
    return named, rest


def out_mode_of(argv: list[str], environ: Mapping[str, str]) -> tuple[OutMode, list[str]]:
    """The output mode, and argv without `--outmode`: the option, else
    FFOUTMODE (when set and not empty), else human.

    Raises:
        CliError: If either names no mode, or `--outmode` has no value.
    """
    named, rest = split_out_mode(argv)
    if named is not None:
        return check_out_mode(named, OUT_MODE_OPTION), rest
    if environ.get(OUT_MODE_VARIABLE):
        return check_out_mode(environ[OUT_MODE_VARIABLE], OUT_MODE_VARIABLE), rest
    return DEFAULT_OUT_MODE, rest


def json_default(value: object) -> object:
    """Bytes as base64 text; anything else JSON can't write, as its text."""
    if isinstance(value, bytes):
        return base64.b64encode(value).decode()
    return str(value)


def json_lines(value: object) -> list[str]:
    return json.dumps(value, indent=2, ensure_ascii=False, default=json_default).splitlines()


def lines_for(command: Command, result: Result, mode: OutMode) -> Lines:
    """A command's result, shown in a mode (ff shows the human lines, for now)."""
    if mode == "json":
        return json_lines(result)
    if mode == "script" and command.script_lines is not None:
        return command.script_lines(result)
    return command.human_lines(result)


def report_error(message: str, mode: OutMode) -> None:
    """An error: `{"errors": [message]}` on stdout in json mode, so a
    reader of the JSON gets it; `ff: message` on stderr otherwise."""
    if mode == "json":
        write_lines(json_lines({"errors": [message]}), sys.stdout)
    else:
        print(f"ff: {message}", file=sys.stderr)


def write_lines(lines: Lines, out: TextIO) -> None:
    """Writes text lines, or bytes as they are (as text where the stream
    takes no bytes)."""
    if isinstance(lines, bytes):
        out.flush()
        if hasattr(out, "buffer"):
            out.buffer.write(lines)
            out.buffer.flush()
        else:
            out.write(lines.decode(errors="replace"))
        return
    if lines:
        out.write("\n".join(lines) + "\n")


# ===================================================================
# Parsing and running
# ===================================================================


def help_order(registry: Registry) -> list[str]:
    """init and clone, then the plugins, then the core."""
    names = list(registry.commands)
    group = {n: 0 if n in FIRST else 2 if registry.commands[n].scope == "core" else 1 for n in names}
    return sorted(names, key=lambda n: group[n])


class UsageError(CliError):
    """The command line doesn't parse (argparse's errors, in json mode)."""


class JsonErrorParser(argparse.ArgumentParser):
    """A parser whose usage errors are raised, to be shown as JSON, instead
    of printed with the usage."""

    def error(self, message: str):
        raise UsageError(f"{self.prog}: {message}")


def build_parser(
    registry: Registry | None = None, only: str | None = None, mode: OutMode = DEFAULT_OUT_MODE
) -> argparse.ArgumentParser:
    """The parser for every command, or for just `only`. In json mode its
    usage errors are raised (UsageError), to be shown as JSON.

    With `only`, that command's plugin is imported for its options. Without
    it, each command is listed by name and help, which needs no imports:
    enough for `ff -h` and for an unknown command's error.

    Raises:
        PluginError: If the plugin of `only` fails to load.
    """
    registry = registry or reg.load(None, CORE)
    parser_class = JsonErrorParser if mode == "json" else argparse.ArgumentParser
    parser = parser_class(
        prog="ff",
        description="Version control on conflict-free histories: merges never conflict.",
    )
    parser.add_argument("-C", dest="cwd", metavar="DIR", help="run as if started in DIR")
    parser.add_argument(
        OUT_MODE_OPTION,
        choices=OUT_MODES,
        help=f"how results are shown (default: ${OUT_MODE_VARIABLE}, else human); "
        "may come anywhere before --",
    )
    sub = parser.add_subparsers(
        dest="command", required=True, metavar="<command>", parser_class=parser_class
    )
    if only is not None:
        command = registry.get(only)
        command.options(sub.add_parser(only, help=command.help, description=command.help))
        return parser
    for name in help_order(registry):
        entry = registry.commands[name]
        sub.add_parser(name, help=entry.help, description=entry.help)
    return parser


def wanted(argv: list[str], registry: Registry) -> str | None:
    """The command argv names, if it's one of the registry's."""
    rest = command_argv(argv)
    return rest[0] if rest and rest[0] in registry.commands else None


def command_argv(argv: list[str]) -> list[str]:
    """The arguments from the command name on, without -C options."""
    rest = list(argv)
    while rest and rest[0].startswith("-C"):
        rest = rest[2:] if rest[0] == "-C" else rest[1:]
    return rest


def start_dir(argv: list[str]) -> Path:
    """The directory -C options (before the command) point to."""
    cwd, rest = Path.cwd(), list(argv)
    while rest and rest[0].startswith("-C"):
        value, rest = (rest[1], rest[2:]) if rest[0] == "-C" else (rest[0][2:], rest[1:])
        cwd = cwd / value
    return cwd.resolve()


def is_piped(stream: TextIO) -> bool:
    """Whether input comes from a pipe or a file, not a terminal."""
    try:
        return not stream.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def read_items(stream: TextIO) -> list[str]:
    """The items piped in: a line each, trimmed, without blank lines."""
    try:
        text = stream.read()
    except (OSError, ValueError):  # a closed or unreadable stdin has no input
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def with_piped(command: Command, args: argparse.Namespace, stdin: TextIO) -> argparse.Namespace:
    """The arguments, with the piped items in `command.piped` when the
    command line gave it none and stdin is piped. The items are added to
    `args.argv` after `--`, so the journal replays them as typed."""
    dest = command.piped
    if dest is None or getattr(args, dest, None) or not is_piped(stdin):
        return args
    items = read_items(stdin)
    if items:
        setattr(args, dest, items)
        args.argv = [*args.argv, *([] if "--" in args.argv else ["--"]), *items]
    return args


def execute(repo: Repo, record: jr.Record) -> None:
    """Runs a recorded command again, quietly, as its author at its time.
    A "remote" command runs its replay function, which doesn't contact the
    remote. Its result isn't shown.

    Raises:
        RepoError: If the command isn't available (its plugin is gone).
    """
    registry = reg.load(repo, CORE)
    try:
        command = registry.get(record.argv[0])
    except reg.PluginError as error:
        raise RepoError(str(error)) from None
    if command is None:
        raise RepoError(f"no command {record.argv[0]!r} (was its plugin removed?)")
    args = build_parser(registry, command.name).parse_args(record.argv)
    ctx = Context(args, repo, repo.root / record.cwd, record.author, record.time, replaying=True)
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            (command.replay or command.run)(ctx)
        except CliError as error:
            raise RepoError(str(error)) from None


def run_recorded(command: Command, ctx: Context) -> Result:
    """Runs a command in a repository, records it in the journal the way
    it asks (see Journaling), and returns its result."""
    repo, argv = ctx.repo, ctx.args.argv
    journal = jr.open_journal(repo, execute)
    current = jr.catch_up(journal, ctx.author, ctx.time)
    rel = ctx.cwd.relative_to(repo.root).as_posix()
    record = jr.Record(
        "command",
        ctx.time,
        ctx.author,
        argv=argv,
        cwd="" if rel == "." else rel,
        effect=command.effect_of(argv),
    )
    if command.journaling == "before":
        jr.record_command(journal, record, current, lambda: None)
        return None
    if command.journaling == "around":
        results: list[Result] = []
        jr.record_command(journal, record, current, lambda: results.append(command.run(ctx)))
        return results[0]
    try:
        return command.run(ctx)
    except Exception as error:
        failure = error  # `error` is unbound once the except block ends

        def fail() -> None:
            raise failure

        jr.record_command(journal, record, current, fail)


def run_command(command: Command, args: argparse.Namespace, cwd: Path) -> Result:
    """Runs a command where it belongs, and returns its result."""
    if not command.needs_repo:
        return command.run(Context(args, None, cwd, author_of(None), now()))
    repo = open_repo(cwd)
    ctx = Context(args, repo, cwd, author_of(repo), now())
    with locked(repo):
        result = run_recorded(command, ctx)
    if command.journaling == "before":
        return command.run(ctx)
    return result


def print_completions(argv: list[str]) -> int:
    words = argv[1:]
    if words[:1] == ["--"]:
        words = words[1:]
    _, cwd, _ = global_prefix(words or [""], Path.cwd())
    registry = reg.load(find_repo(cwd), CORE)
    found = complete(registry, words, Path.cwd(), find_repo)
    if found:
        print("\n".join(found))
    return 0


def main(argv: list[str] | None = None, stdin: TextIO | None = None) -> int:
    """Runs one ff command and prints its result. Returns the exit status:
    0, 1 for an error, 2 for a command line that doesn't parse. `stdin`
    (sys.stdin by default) is where piped items come from."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["__complete"]:
        return print_completions(argv)
    try:
        mode, argv = out_mode_of(argv, os.environ)
    except CliError as error:  # no mode to show it in: stderr, as in human mode
        report_error(str(error), DEFAULT_OUT_MODE)
        return 1
    cwd = start_dir(argv)
    registry = reg.load(find_repo(cwd), CORE)
    for problem in registry.problems:
        print(f"ff: warning: {problem}", file=sys.stderr)
    try:
        args = build_parser(registry, wanted(argv, registry), mode).parse_args(argv)
        args.argv = command_argv(argv)
        command = registry.get(args.command)
        args = with_piped(command, args, sys.stdin if stdin is None else stdin)
        result = run_command(command, args, cwd)
    except UsageError as error:
        report_error(str(error), mode)
        return 2
    except (RepoError, CliError, MissingObject, reg.PluginError) as error:
        report_error(error.args[0] if error.args else str(error), mode)
        return 1
    write_lines(lines_for(command, result, mode), sys.stdout)
    return 0


def run_captured(root: Path, argv: list[str]) -> tuple[int, str]:
    """Runs an ff command in `root`, returning its exit status and output.
    Nothing is piped in: stdin stays the caller's (serve reads it)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = main(["-C", str(root), *argv], stdin=io.StringIO())
        except SystemExit as exit:  # argparse errors and -h
            code = exit.code if isinstance(exit.code, int) else 1
    return code, out.getvalue()


if __name__ == "__main__":
    sys.exit(main())
