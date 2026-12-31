"""Link: match the names definitions use to definitions, across modules,
and to the external packages (with their release versions) for the rest.
"""

from __future__ import annotations

import platform
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib import metadata

from fancy_types.domains import Domain

from .scan import Definition, ModuleScan, Qualname

UNKNOWN = "unknown"
"""The version of a package that isn't installed: its pins still record
that it's used, and move once it's installed."""


@dataclass(frozen=True)
class Index:
    """Everything scanned: what can be matched, and how modules re-export."""

    names: frozenset[Qualname]
    aliases: Mapping[Qualname, Mapping[str, str]]
    stars: Mapping[Qualname, tuple[Qualname, ...]]
    roots: frozenset[str]
    """The top-level names of scanned modules: a name under one that can't
    be matched is skipped, not taken for an external package."""
    bases: Mapping[Qualname, tuple[str, ...]] = field(default_factory=dict)
    """Each class's bases, as dotted names."""


def index(scans: Iterable[ModuleScan]) -> Index:
    scans = list(scans)
    return Index(
        frozenset(d.name for s in scans for d in s.definitions),
        {s.module: s.aliases for s in scans},
        {s.module: s.stars for s in scans},
        frozenset(s.module.split(".")[0] for s in scans),
        {d.name: d.bases for s in scans for d in s.definitions if d.kind == "class"},
    )


def match(idx: Index, dotted: str, depth: int = 0) -> Qualname | None:
    """The definition a dotted name means: the longest prefix that's a
    definition. Under a scanned module, a name the module only imports
    (a re-export, or `import *`) is followed to where it's defined."""
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        prefix, rest = ".".join(parts[:end]), parts[end:]
        if rest and prefix in idx.aliases and depth < 8:
            head, tail = rest[0], rest[1:]
            aliased = idx.aliases[prefix].get(head)
            targets = [aliased] if aliased else []
            targets += [f"{star}.{head}" for star in idx.stars[prefix]]
            for target in targets:
                found = match(idx, ".".join([target, *tail]), depth + 1)
                if found is not None:
                    return found
        if rest and prefix in idx.bases:
            return attribute(idx, prefix, rest[0], depth)
        if prefix in idx.names:
            return prefix
    return None


def inherited(idx: Index, cls: Qualname, name: str, depth: int) -> Qualname | None:
    """`cls.name`, or the first base class's that defines it."""
    if f"{cls}.{name}" in idx.names:
        return f"{cls}.{name}"
    for base in idx.bases.get(cls, ()):
        found = match(idx, base, depth + 1) if depth < 8 else None
        if found in idx.bases:
            found = inherited(idx, found, name, depth + 1)
            if found is not None:
                return found
    return None


def attribute(idx: Index, cls: Qualname, name: str, depth: int) -> Qualname | None:
    """What `cls.name` (or `self.name` in its methods) means when the class
    doesn't define `name`: a base class's member, or else an attribute
    made at run time, by `__init__`. Never the class itself: its methods
    would then depend on it, and it on them, as one cycle."""
    return inherited(idx, cls, name, depth) or inherited(idx, cls, "__init__", depth)


@cache
def distributions() -> Mapping[str, list[str]]:
    return metadata.packages_distributions()


@cache
def external(top: str) -> Domain:
    """The domain for a package outside the scanned code: the standard
    library is "python" at the running version; an installed package is
    its distribution at its version."""
    if top in sys.stdlib_module_names or top in sys.builtin_module_names:
        return Domain(
            "python", "external", source="stdlib", value=platform.python_version()
        )
    for dist in distributions().get(top, []):
        try:
            return Domain(dist, "external", source="pypi", value=metadata.version(dist))
        except metadata.PackageNotFoundError:
            continue
    return Domain(top, "external", source=UNKNOWN, value=UNKNOWN)


@dataclass(frozen=True)
class Needs:
    """What one definition depends on."""

    internal: frozenset[Qualname]
    external: frozenset[str]
    """Domain names of external packages."""


def needs(idx: Index, definition: Definition) -> Needs:
    """Its members, the definitions it uses, and the packages it uses."""
    internal, outside = set(definition.members), set()
    for ref in definition.refs:
        found = match(idx, ref)
        if found is not None:
            internal.add(found)
        elif ref.split(".")[0] not in idx.roots:
            outside.add(external(ref.split(".")[0]).name)
    internal.discard(definition.name)
    return Needs(frozenset(internal), frozenset(outside))


def externals(idx: Index, definitions: Iterable[Definition]) -> dict[str, Domain]:
    """Every external package the definitions use, by domain name."""
    found = {}
    for definition in definitions:
        for ref in definition.refs:
            top = ref.split(".")[0]
            if match(idx, ref) is None and top not in idx.roots:
                domain = external(top)
                found[domain.name] = domain
    return found
