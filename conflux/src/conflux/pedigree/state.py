"""State: the pedigree of every definition, kept as versioned values.

Two values, each a conflux Value, so they're versioned and sync:

    domains   Domains: every thing's own version. A definition's value is
              its content hash ("conflux.change.cancelled" =
              <hash of its code>); an external package's is its release
              ("numpy" = "1.26.4", "python" = "3.12.4").
    nodes     A Dependent for each definition: its content hash, and a pin
              on everything it depends on, at that thing's pedigree (for a
              package, its release). Its digest is its pedigree.

`observe` takes a fresh scan, records the new versions, re-pins every
dependent (so a change reaches everything that depends on it, however
indirectly) and reports what moved and why.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from conflux.change import change_from_json, change_to_json
from conflux.dependent import Dependent, Drift, Spec, plan
from conflux.domains import Domain, Domains
from conflux.hashing import Hash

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
    idx: Index, definitions: Iterable[Definition], held: Mapping[Qualname, Spec]
) -> dict[Qualname, Spec]:
    """Each definition's content and the names it should pin; pins already
    held keep their version until planning."""
    specs = {}
    for d in definitions:
        n = needs(idx, d)
        pinned = held[d.name].depends if d.name in held else {}
        names = sorted(n.internal | n.external)
        specs[d.name] = Spec(d.content, {x: pinned.get(x, PLACEHOLDER) for x in names})
    return specs


def observe(pedigree: Pedigree, scans: Iterable[ModuleScan]) -> list[Moved]:
    """Records a scan: every definition's version, and every pedigree
    recomputed from it. Definitions no longer found are dropped.

    Returns:
        What moved, by name.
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
    versions = {name: d.value for name, d in packages.items()}
    planned = plan(wanted(idx, definitions, held), versions)

    moved = []
    for name, spec in sorted(planned.items()):
        before = held.get(name)
        if before is not None and before.digest == spec.digest:
            continue
        node = pedigree.nodes.setdefault(name, Dependent(replica=pedigree.replica))
        pins = node.become(spec)
        content = before is None or before.content != spec.content
        moved.append(Moved(name, before and before.digest, spec.digest, content, pins))
    for name in sorted(set(held) - set(planned)):
        del pedigree.nodes[name]
        moved.append(Moved(name, held[name].digest, None, True, {}))
    return moved


def pedigrees(pedigree: Pedigree) -> dict[Qualname, Hash]:
    return {name: node.digest for name, node in sorted(pedigree.nodes.items())}


# ===================================================================
# Saving: every change, so the history is kept
# ===================================================================


def save(pedigree: Pedigree, path: Path) -> None:
    data = {
        "replica": pedigree.replica,
        "domains": [change_to_json(c) for c in pedigree.domains.changes()],
        "nodes": {
            name: [change_to_json(c) for c in node.changes()]
            for name, node in sorted(pedigree.nodes.items())
        },
    }
    path.write_text(json.dumps(data, separators=(",", ":")) + "\n")


def load(path: Path, replica: str | None = None) -> Pedigree:
    """A saved pedigree, or an empty one if the file doesn't exist."""
    if not path.exists():
        return empty(replica or "local")
    data = json.loads(path.read_text())
    replica = replica or data["replica"]
    pedigree = empty(replica)
    pedigree.domains.merge(change_from_json(c) for c in data["domains"])
    for name, changes in data["nodes"].items():
        node = Dependent(replica=replica)
        node.merge(change_from_json(c) for c in changes)
        pedigree.nodes[name] = node
    return pedigree
