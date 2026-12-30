"""Domains: `cit domain` declares them, `cit config` shows the
configuration. A plugin with subcommand-aware completions: the name after
`set`, `pin`, or `rm` completes to a declared domain, and the kind after
`add NAME` to a kind."""

from __future__ import annotations

import json

from conflux.vcs import commands as cmd
from conflux.vcs import completers as comp
from conflux.vcs import domains as dom
from conflux.vcs.plugin import Command, Completion, Context, require, short
from conflux.vcs.repo import Repo, head_commit
from fancy_types.hashing import short_of

USAGE = """usage:
  cit domain                                  list the domains
  cit domain add NAME KIND [--path P] [--source S] [--value V]
                                             KIND: folder, submodule, store, external, meta, or your own
  cit domain set NAME VALUE                   assign a value (resolves a conflict)
  cit domain pin NAME                         pin a submodule to its current commit
  cit domain rm NAME"""

ACTIONS = ["list", "add", "set", "pin", "rm"]


def domain_line(domain: dom.Domain) -> str:
    where = domain.path or domain.source or ""
    shown = dom.show_value(domain.value) if domain.value is not None else ""
    if domain.kind == "submodule":
        shown = short_of(shown)
    value = f"= {shown}" if shown else ""
    source = f"  (from {domain.source})" if domain.path and domain.source else ""
    return f"{domain.name:<14} {domain.kind:<10} {where:<18} {value}{source}".rstrip()


def list_domains(repo: Repo) -> None:
    for _, found in sorted(dom.group_by_name(cmd.read_domains(repo)).items()):
        for domain in found:
            print(domain_line(domain) + ("  (conflict)" if len(found) > 1 else ""))


def edit_for(ctx: Context):
    """The edit to the declarations that the action asks for."""
    a = ctx.args
    name, arg = a.name, a.arg
    if a.action == "add":
        value = dom.parse_declared_value(a.value) if a.value is not None else None
        path = (ctx.path(a.path) or ".") if a.path else None
        new = dom.Domain(name, arg, path=path, source=a.source, value=value)
        return lambda ds: dom.add(ds, new)
    if a.action == "set":
        return lambda ds: dom.assign(ds, name, dom.parse_declared_value(arg))
    if a.action == "pin":
        commit = cmd.pin_value(ctx.repo, name)
        return lambda ds: dom.assign(ds, name, commit)
    return lambda ds: dom.remove(ds, name)


def run_domain(ctx: Context) -> None:
    a = ctx.args
    if a.action in (None, "list"):
        list_domains(ctx.repo)
        return
    require(a.name is not None and (a.action not in ("add", "set") or a.arg), USAGE)
    cmd.edit_domains(ctx.repo, edit_for(ctx))
    print(f"{a.action} {a.name}: {dom.DOMAINS_FILE} updated (commit it to record it)")


def domain_options(p) -> None:
    p.add_argument("action", nargs="?", choices=ACTIONS)
    p.add_argument("name", nargs="?")
    p.add_argument("arg", nargs="?", metavar="KIND|VALUE")
    p.add_argument("--path", help="for folder, submodule, and store domains")
    p.add_argument("--source", help="where a submodule or dependency comes from")
    p.add_argument("--value", help="the initial value (JSON or text)")


def complete_name(c: Completion) -> list[str]:
    return comp.domains(c) if c.words[1:2] in (("set",), ("pin",), ("rm",)) else []


def complete_arg(c: Completion) -> list[str]:
    return list(dom.KINDS) if c.words[1:2] == ("add",) else []


def submodule_notes(repo: Repo, domains: list[dom.Domain]) -> dict[str, str]:
    """For the work tree: submodules whose repository moved off its pin."""
    notes = {}
    for name, found in dom.group_by_name(domains).items():
        if found[0].kind != "submodule":
            continue
        nested = cmd.nested_repo(repo, found[0])
        current = head_commit(nested) if nested else None
        if current is None:
            notes[name] = f"{found[0].path} is missing"
        elif current != found[0].value:
            notes[name] = (
                f"{found[0].path} is at {short(current)}; cit domain pin {name}"
            )
    return notes


def run_config(ctx: Context) -> None:
    repo, rev = ctx.repo, ctx.args.rev
    domains, configuration = cmd.configuration(repo, rev)
    cid = dom.configuration_id(configuration)
    if ctx.args.json:
        project = {
            "configuration": cid,
            "domains": dom.described(configuration, domains),
        }
        print(json.dumps(project, indent=2, sort_keys=True))
        return
    notes = submodule_notes(repo, domains) if rev == "work" else {}
    where = "the work tree" if rev == "work" else rev
    print(f"configuration {short_of(cid)}  ({where}, {len(configuration)} domains)")
    for equation in configuration:
        note = notes.get(equation.domain, "")
        if equation.is_conflict:
            note = f"conflict: cit domain set {equation.domain} VALUE"
        text = dom.equation_text(equation)
        print(f"{text:<40}  ({note})" if note else text)


def config_options(p) -> None:
    p.add_argument(
        "rev", nargs="?", default="work", help="work (default), index, or a revision"
    )
    p.add_argument("--json", action="store_true", help="the project as a dict")


def config_revs(c: Completion) -> list[str]:
    return ["work", "index", *comp.revisions(c)]


COMMANDS = [
    Command(
        "domain",
        "declare the project's domains (folders, submodules, dependencies, metadata)",
        run_domain,
        domain_options,
        lists=True,
        complete={"name": complete_name, "arg": complete_arg, "path": comp.paths},
    ),
    Command(
        "config",
        "show the configuration: each domain's value (equations)",
        run_config,
        config_options,
        effect="reads",
        complete={"rev": config_revs},
    ),
]
