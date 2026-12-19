"""Scan: Python source to definitions, each with its own content hash and
the dotted names it uses.

Every module, class, function, method, and module-level value is a
definition, named by its dotted path ("conflux.change.Change.digest").
A container (module, class, function) holds its members: its content is
its own code with each member replaced by a marker, and it uses each
member, so a change to a method moves its class's pedigree too.

Content is hashed as parsed (`ast.unparse`), without docstrings, so
formatting, comments, and documentation don't count; code does.

Names a definition uses are resolved as Python would: local variables are
skipped, enclosing functions are searched, then the module's own members,
then its imports. `self.x` and `cls.x` in a method name the class's `x`.
What comes out is a dotted name, not yet matched to anything: `link`
matches names across modules (following re-exports and `import *`), and
any it can't match inside the scanned code are external packages.
"""

from __future__ import annotations

import ast
import builtins
import copy
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from conflux.hashing import Hash, content_hash

Qualname = str
"""A definition's dotted name: "conflux.change.Change.digest"."""

Kind = str
"""module, class, function, method, or value."""

BUILTINS = frozenset(dir(builtins))
SKIPPED_DIRS = frozenset({"__pycache__", "build", "dist", "node_modules"})


@dataclass(frozen=True)
class Source:
    """One Python file and the module name it's imported as."""

    module: Qualname
    path: Path
    package: bool
    """It's an `__init__.py`: relative imports start from it, not beside it."""


@dataclass(frozen=True)
class Definition:
    """One module, class, function, method, or value."""

    name: Qualname
    kind: Kind
    content: Hash
    """The hash of its own code (members replaced by markers)."""
    refs: frozenset[str]
    """The dotted names it uses, with imports resolved; not yet matched."""
    members: tuple[Qualname, ...]
    path: Path
    line: int
    bases: tuple[str, ...] = ()
    """For a class: its base classes, as dotted names."""


@dataclass(frozen=True)
class ModuleScan:
    """A module's definitions, and what its own namespace imports (for
    following re-exports from other modules)."""

    module: Qualname
    definitions: tuple[Definition, ...]
    aliases: Mapping[str, str]
    stars: tuple[Qualname, ...]


# ===================================================================
# Finding sources
# ===================================================================


def module_name(path: Path) -> Qualname:
    """The name a file is imported as: its stem, under every enclosing
    folder that is a package (has an `__init__.py`)."""
    parts = [] if path.name == "__init__.py" else [path.stem]
    folder = path.parent
    while (folder / "__init__.py").exists():
        parts.insert(0, folder.name)
        folder = folder.parent
    return ".".join(parts) or path.parent.name


def python_files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return sorted(
        f
        for f in path.rglob("*.py")
        if not any(p.startswith(".") or p in SKIPPED_DIRS for p in f.parts[:-1])
    )


def sources(paths: Path | str | Iterable[Path | str]) -> list[Source]:
    """Every Python file under one path or several (files or folders)."""
    paths = [paths] if isinstance(paths, (str, Path)) else paths
    found = {f.resolve(): f for p in paths for f in python_files(Path(p))}
    return [
        Source(module_name(f.resolve()), f, f.name == "__init__.py")
        for f in found.values()
    ]


# ===================================================================
# Imports
# ===================================================================


def absolute(source: Source, level: int, target: str | None) -> str:
    """The absolute module a (possibly relative) import names."""
    if level == 0:
        return target or ""
    base = source.module.split(".")
    if not source.package:
        base = base[:-1]
    base = base[: len(base) - (level - 1)]
    return ".".join([*base, *([target] if target else [])])


def imports(source: Source, statement: ast.stmt) -> tuple[dict[str, str], list[str]]:
    """What an import statement binds: {alias: dotted target}, and the
    modules it star-imports."""
    if isinstance(statement, ast.Import):
        return {
            (a.asname or a.name.split(".")[0]): (
                a.name if a.asname else a.name.split(".")[0]
            )
            for a in statement.names
        }, []
    if isinstance(statement, ast.ImportFrom):
        module = absolute(source, statement.level, statement.module)
        stars = [module for a in statement.names if a.name == "*"]
        bound = {
            (a.asname or a.name): f"{module}.{a.name}"
            for a in statement.names
            if a.name != "*"
        }
        return bound, stars
    return {}, []


# ===================================================================
# Scopes
# ===================================================================


@dataclass(frozen=True)
class Scope:
    """What names mean inside one definition."""

    name: Qualname
    kind: Kind
    members: Mapping[str, Qualname]
    locals: frozenset[str]
    aliases: Mapping[str, str]
    stars: tuple[Qualname, ...] = ()
    owner: Qualname | None = None
    """For a method: the class that `self` and `cls` name."""
    parent: Scope | None = None


def lookup(scope: Scope, first: str) -> str | None:
    """What a name means in a scope, as a dotted name; None for a local
    variable, a builtin, or nothing known. Class scopes are skipped by the
    functions inside them, as in Python."""
    if scope.owner and first in ("self", "cls"):
        return scope.owner
    current: Scope | None = scope
    while current is not None:
        if current is scope or current.kind != "class":
            if first in current.members:
                return current.members[first]
            if first in current.aliases:
                return current.aliases[first]
            if first in current.locals:
                return None
        if current.parent is None:  # the module
            if first in BUILTINS or not current.stars:
                return None
            return f"{current.stars[0]}.{first}"
        current = current.parent
    return None


# ===================================================================
# Walking one definition's own code
# ===================================================================


@dataclass
class Found:
    chains: list[tuple[str, ...]] = field(default_factory=list)
    stored: set[str] = field(default_factory=set)
    declared_global: set[str] = field(default_factory=set)
    aliases: dict[str, str] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)


def chain_of(node: ast.Attribute) -> tuple[tuple[str, ...], ast.AST]:
    """("a", "b", "c") for `a.b.c`, and the node under the dotted part."""
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return (node.id, *reversed(attrs)), node
    return (), node


def walk(source: Source, nodes: Iterable[ast.AST], skip: set[int]) -> Found:
    """The names used and bound in some code, not entering `skip` nodes
    (members, which are definitions of their own)."""
    found = Found()
    pending = list(nodes)
    while pending:
        node = pending.pop()
        if id(node) in skip:
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bound, stars = imports(source, node)
            found.aliases.update(bound)
            found.stars.extend(stars)
            continue
        if isinstance(node, ast.Attribute):
            chain, base = chain_of(node)
            if chain:
                found.chains.append(chain)
                continue
            pending.append(base)
            continue
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                found.chains.append((node.id,))
            else:
                found.stored.add(node.id)
            continue
        if isinstance(node, ast.arg):
            found.stored.add(node.arg)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            found.declared_global.update(node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            found.stored.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            found.stored.add(node.name)
        pending.extend(ast.iter_child_nodes(node))
    return found


# ===================================================================
# Definitions
# ===================================================================

DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def value_targets(statement: ast.stmt) -> list[str]:
    """The names a module-level assignment defines as values."""
    if isinstance(statement, ast.Assign):
        return [t.id for t in statement.targets if isinstance(t, ast.Name)]
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return [statement.target.id]
    return []


def without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    first = body[0] if body else None
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return body[1:]
    return body


def member_kind(container: Kind, node: ast.stmt) -> Kind:
    if isinstance(node, ast.ClassDef):
        return "class"
    if not isinstance(node, DEFS):
        return "value"
    return "method" if container == "class" else "function"


def members_of(kind: Kind, body: list[ast.stmt]) -> dict[str, list[ast.stmt]]:
    """A container's members by name: its classes and functions, and at
    module level its values too. A name defined twice has both."""
    found: dict[str, list[ast.stmt]] = {}
    for statement in body:
        if isinstance(statement, DEFS):
            found.setdefault(statement.name, []).append(statement)
        elif kind == "module":
            for name in value_targets(statement):
                found.setdefault(name, []).append(statement)
    return found


def marker(name: str) -> ast.stmt:
    return ast.Expr(ast.Constant(f"<member {name}>"))


def own_code(node: ast.AST, members: dict[str, list[ast.stmt]]) -> str:
    """A definition's code, members replaced by markers, docstring gone."""
    by_id = {id(s): name for name, found in members.items() for s in found}
    body = [
        marker(by_id[id(s)]) if id(s) in by_id else s
        for s in without_docstring(node.body)
    ]
    if isinstance(node, ast.Module):
        return ast.unparse(ast.Module(body=body, type_ignores=[]))
    copied = copy.copy(node)
    copied.body = body or [ast.Pass()]
    return ast.unparse(copied)


def resolve_chains(scope: Scope, chains: Iterable[tuple[str, ...]]) -> set[str]:
    resolved = set()
    for first, *rest in chains:
        target = lookup(scope, first)
        if target is not None:
            resolved.add(".".join([target, *rest]))
    return resolved


def bases_of(node: ast.ClassDef, scope: Scope | None) -> tuple[str, ...]:
    """A class's bases as dotted names, resolved where the class is."""
    chains = []
    for base in node.bases:
        if isinstance(base, ast.Name):
            chains.append((base.id,))
        elif isinstance(base, ast.Attribute):
            chains.append(chain_of(base)[0])
    if scope is None:
        return ()
    return tuple(sorted(resolve_chains(scope, [c for c in chains if c])))


def define(
    source: Source,
    node: ast.AST,
    name: Qualname,
    kind: Kind,
    parent: Scope | None,
) -> Iterator[Definition]:
    """A definition and, recursively, its members."""
    members = members_of(kind, node.body)
    member_nodes = {id(s) for found in members.values() for s in found}
    own = walk(source, ast.iter_child_nodes(node), member_nodes)
    if not isinstance(node, ast.Module):
        own.stored.discard(node.name)
    qualnames = {m: f"{name}.{m}" for m in members}
    owner = parent.name if parent and parent.kind == "class" else None
    scope = Scope(
        name,
        kind,
        qualnames,
        frozenset(own.stored - own.declared_global),
        own.aliases,
        tuple(own.stars),
        owner if kind == "method" else None,
        parent,
    )
    refs = resolve_chains(scope, own.chains) - {name}
    bases = bases_of(node, parent) if isinstance(node, ast.ClassDef) else ()
    yield Definition(
        name,
        kind,
        content_hash(own_code(node, members)),
        frozenset(refs),
        tuple(qualnames.values()),
        source.path,
        getattr(node, "lineno", 1),
        bases,
    )
    for member, statements in members.items():
        yield from define_member(source, statements, qualnames[member], kind, scope)


def define_member(
    source: Source,
    statements: list[ast.stmt],
    name: Qualname,
    container: Kind,
    scope: Scope,
) -> Iterator[Definition]:
    """A member: a definition, or several of the same name merged."""
    kind = member_kind(container, statements[-1])
    if kind == "value":
        found = walk(source, statements, set())
        code = "\n".join(ast.unparse(s) for s in statements)
        refs = resolve_chains(scope, found.chains) - {name}
        yield Definition(
            name,
            kind,
            content_hash(code),
            frozenset(refs),
            (),
            source.path,
            statements[0].lineno,
        )
        return
    if len(statements) == 1:
        yield from define(source, statements[0], name, kind, scope)
        return
    # Defined more than once (overloads, conditional definitions): one
    # definition of all of them, whose members are each one's members.
    parts = [list(define(source, s, name, kind, scope)) for s in statements]
    heads = [found[0] for found in parts]
    yield Definition(
        name,
        kind,
        content_hash("\n".join(h.content for h in heads)),
        frozenset().union(*(h.refs for h in heads)),
        tuple(dict.fromkeys(m for h in heads for m in h.members)),
        source.path,
        heads[0].line,
    )
    merged = {}
    for found in parts:
        for definition in found[1:]:
            merged.setdefault(definition.name, definition)
    yield from merged.values()


def scan_module(source: Source, text: str | None = None) -> ModuleScan:
    """A module's definitions.

    Raises:
        SyntaxError: If it doesn't parse.
    """
    text = source.path.read_text() if text is None else text
    tree = ast.parse(text, filename=str(source.path))
    definitions = tuple(define(source, tree, source.module, "module", None))
    found = walk(source, tree.body, {id(s) for s in tree.body if isinstance(s, DEFS)})
    return ModuleScan(source.module, definitions, found.aliases, tuple(found.stars))


def scan(paths: Path | str | Iterable[Path | str]) -> list[ModuleScan]:
    """Every module under one path or several."""
    return [scan_module(s) for s in sources(paths)]
