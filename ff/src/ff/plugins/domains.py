"""Domains: `ff domain` declares them, `ff config` shows the
configuration. A plugin with subcommand-aware completions: the name after
`set`, `pin`, or `rm` completes to a declared domain, and the kind after
`add NAME` to a kind."""

from __future__ import annotations

from fancy_types.hashing import short_of

from ff import commands as cmd
from ff import completers as comp
from ff import domains as dom
from ff.plugin import Command, Completion, Context, Result, require, short
from ff.repo import Repo, head_commit

USAGE = """usage:
  ff domain                                  list the domains
  ff domain add NAME KIND [--path P] [--source S] [--value V]
                                             KIND: folder, submodule, store, external, meta, or your own
  ff domain set NAME VALUE                   assign a value (resolves a conflict)
  ff domain pin NAME                         pin a submodule to its current commit
  ff domain rm NAME"""

ACTIONS = ["list", "add", "set", "pin", "rm"]


def domain_of(domain: dom.Domain, conflict: bool) -> dict:
    return {
        "name": domain.name,
        "kind": domain.kind,
        "path": domain.path,
        "source": domain.source,
        "value": domain.value,
        "shown": dom.show_value(domain.value) if domain.value is not None else "",
        "conflict": conflict,
    }


def domain_line(d: dict) -> str:
    where = d["path"] or d["source"] or ""
    shown = short_of(d["shown"]) if d["kind"] == "submodule" else d["shown"]
    value = f"= {shown}" if shown else ""
    source = f"  (from {d['source']})" if d["path"] and d["source"] else ""
    line = f"{d['name']:<14} {d['kind']:<10} {where:<18} {value}{source}".rstrip()
    return line + ("  (conflict)" if d["conflict"] else "")


def list_domains(repo: Repo) -> list[dict]:
    return [
        domain_of(domain, len(found) > 1)
        for _, found in sorted(dom.group_by_name(cmd.read_domains(repo)).items())
        for domain in found
    ]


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


def run_domain(ctx: Context) -> Result:
    a = ctx.args
    if a.action in (None, "list"):
        return {"domains": list_domains(ctx.repo)}
    require(a.name is not None and (a.action not in ("add", "set") or a.arg), USAGE)
    cmd.edit_domains(ctx.repo, edit_for(ctx))
    return {"action": a.action, "name": a.name, "file": dom.DOMAINS_FILE}


def domain_lines(r: dict) -> list[str]:
    if "domains" in r:
        return [domain_line(d) for d in r["domains"]]
    return [f"{r['action']} {r['name']}: {r['file']} updated (commit it to record it)"]


def domain_script(r: dict) -> list[str]:
    return [d["name"] for d in r["domains"]] if "domains" in r else [r["name"]]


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
                f"{found[0].path} is at {short(current)}; ff domain pin {name}"
            )
    return notes


def run_config(ctx: Context) -> Result:
    """The configuration: its id, the project as a dict of domains (what
    `--outmode=json` is for), and an equation per domain, with a note."""
    repo, rev = ctx.repo, ctx.args.rev
    domains, configuration = cmd.configuration(repo, rev)
    notes = submodule_notes(repo, domains) if rev == "work" else {}
    equations = []
    for equation in configuration:
        note = notes.get(equation.domain, "")
        if equation.is_conflict:
            note = f"conflict: ff domain set {equation.domain} VALUE"
        equations.append({"domain": equation.domain, "text": dom.equation_text(equation), "note": note})
    return {
        "configuration": dom.configuration_id(configuration),
        "rev": rev,
        "domains": dom.described(configuration, domains),
        "equations": equations,
    }


def config_lines(r: dict) -> list[str]:
    where = "the work tree" if r["rev"] == "work" else r["rev"]
    head = f"configuration {short_of(r['configuration'])}  ({where}, {len(r['equations'])} domains)"
    return [head, *(f"{e['text']:<40}  ({e['note']})" if e["note"] else e["text"] for e in r["equations"])]


def config_options(p) -> None:
    p.add_argument("rev", nargs="?", default="work", help="work (default), index, or a revision")


def config_revs(c: Completion) -> list[str]:
    return ["work", "index", *comp.revisions(c)]


COMMANDS = [
    Command(
        "domain",
        "declare the project's domains (folders, submodules, dependencies, metadata)",
        run_domain,
        domain_options,
        human_lines=domain_lines,
        script_lines=domain_script,
        lists=True,
        complete={"name": complete_name, "arg": complete_arg, "path": comp.paths},
    ),
    Command(
        "config",
        "show the configuration: each domain's value (equations)",
        run_config,
        config_options,
        human_lines=config_lines,
        script_lines=lambda r: [e["text"] for e in r["equations"]],
        effect="reads",
        complete={"rev": config_revs},
    ),
]
