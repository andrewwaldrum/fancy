"""State: the pedigree of every definition, kept as versioned values.

Two values, each a fancy_types Value, so they're versioned and sync:

    domains   Domains: every thing's own version. A definition's value is
              its content hash ("fancy_types.change.cancelled" =
              <hash of its code>); an external package's is its release
              ("numpy" = "1.26.4", "python" = "3.12.4").
    nodes     A Dependent for each definition: its content hash, and a pin
              on everything it depends on, at that thing's pedigree (for a
              package, its release). Its hash is its pedigree.

`observe` takes a fresh scan, records the new versions, re-pins every
dependent (so a change reaches everything that depends on it, however
indirectly) and reports what moved and why. A pedigree hashes the versions
pinned, not their names, so a definition that only moves keeps its
pedigree and moves nothing else. `store` saves all this in `.pp`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from fancy_types.dependent import Dependent, Drift, NodeSpec, plan_updates
from fancy_types.domains import Domain, Domains
from fancy_types.hashing import Hash

from .link import Index, externals, index, needs
from .scan import Definition, ModuleScan, Qualname

PLACEHOLDER = ""
"""A new pin's version before planning sets it."""


@dataclass
class Pedigree:
    replica: str
    domains: Domains
    nodes: dict[Qualname, Dependent] = field(default_factory=dict)


def empty(replica: str = "local") -> Pedigree:
    return Pedigree(replica, Domains(replica=replica))


@dataclass(frozen=True)
class Moved:
    """A definition whose pedigree changed, and why."""

    name: Qualname
    before: Hash | None
    """None: it's new."""
    after: Hash | None
    """None: it's gone."""
    content: bool
    """Its own code changed."""
    pins: Mapping[str, Drift]
    """What it depends on that changed (or was added, or dropped)."""
    was: Qualname | None = None
    """For a new name: the name it had, if it moved here unchanged."""


# ===================================================================
# Observing a scan
# ===================================================================


def declarations(
    definitions: Iterable[Definition], packages: Mapping[str, Domain]
) -> list[Domain]:
    """A domain for every definition (valued by its content hash) and
    package (valued by its release)."""
    own = [
        Domain(d.name, d.kind, source=f"{d.path}:{d.line}", value=d.content)
        for d in definitions
    ]
    return [*own, *packages.values()]


def wanted(
    idx: Index, definitions: Iterable[Definition], held: Mapping[Qualname, NodeSpec]
) -> dict[Qualname, NodeSpec]:
    """Each definition's content and the names it should pin; pins already
    held keep their version until planning."""
    specs = {}
    for d in definitions:
        n = needs(idx, d)
        pinned = held[d.name].depends if d.name in held else {}
        names = sorted(n.internal | n.external)
        specs[d.name] = NodeSpec(
            d.content, {x: pinned.get(x, PLACEHOLDER) for x in names}
        )
    return specs


def without_renames(pins: Mapping[str, Drift]) -> dict[str, Drift]:
    """Pin changes but those that only renamed a pin: a version dropped
    under one name and added under another is the same thing, moved."""
    dropped = {d.pinned for d in pins.values() if d.current is None}
    added = {d.current for d in pins.values() if d.pinned is None}
    return {
        name: d
        for name, d in pins.items()
        if not (d.current is None and d.pinned in added)
        and not (d.pinned is None and d.current in dropped)
    }


def pinned_version(domain: Domain) -> str:
    """What a dependent pins a package at: its name and release, since
    pedigrees hash versions without names ("numpy==1.26.4")."""
    return f"{domain.name}=={domain.value}"


def observe(pedigree: Pedigree, scans: Iterable[ModuleScan]) -> list[Moved]:
    """Records a scan: every definition's version, and every pedigree
    recomputed from it. Definitions no longer found are dropped.

    Returns:
        What moved, by name: pedigrees that changed, new and gone
        definitions, and definitions that moved to a new name unchanged
        (`was` says from where; nothing that depends on them moves).
    """
    scans = list(scans)
    idx = index(scans)
    definitions = [d for s in scans for d in s.definitions]
    packages = externals(idx, definitions)

    declared = declarations(definitions, packages)
    names = {d.name for d in declared}
    pedigree.domains.declare(declared)
    pedigree.domains.remove([n for n in pedigree.domains.value if n not in names])

    held = {name: node.spec() for name, node in pedigree.nodes.items()}
    versions = {name: pinned_version(d) for name, d in packages.items()}
    planned = plan_updates(wanted(idx, definitions, held), versions)

    gone = {held[n].hash: n for n in sorted(set(held) - set(planned))}
    moved = []
    for name, spec in sorted(planned.items()):
        before = held.get(name)
        if before == spec:
            continue
        node = pedigree.nodes.setdefault(name, Dependent(replica=pedigree.replica))
        pins = without_renames(node.become(spec))
        if before is None:
            was = gone.pop(spec.hash, None)
            moved.append(Moved(name, None, spec.hash, True, pins, was))
        elif before.hash != spec.hash:
            content = before.content != spec.content
            moved.append(Moved(name, before.hash, spec.hash, content, pins))
    kept = set(gone.values())
    for name in sorted(set(held) - set(planned)):
        del pedigree.nodes[name]
        if name in kept:
            moved.append(Moved(name, held[name].hash, None, True, {}))
    return moved


def pedigrees(pedigree: Pedigree) -> dict[Qualname, Hash]:
    return {name: node.hash for name, node in sorted(pedigree.nodes.items())}


def closure(pedigree: Pedigree, names: Iterable[Qualname]) -> set[Qualname]:
    """The names and everything they depend on, however indirectly."""
    found: set[Qualname] = set()
    pending = [n for n in names if n in pedigree.nodes]
    while pending:
        name = pending.pop()
        if name in found:
            continue
        found.add(name)
        pending.extend(n for n in pedigree.nodes[name].depends if n in pedigree.nodes)
    return found
