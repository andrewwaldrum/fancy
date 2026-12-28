"""Dependent: a Value that records exactly what something depends on.

A Dependent describes one thing (a function, a module, a file) by the
hash of its own content and, for each name it uses, the hash of the
version it was made against:

    >>> g = Dependent(replica="a")
    >>> g.set_content(content_hash("def g(x): return x + 1"))
    >>> f = Dependent(replica="a")
    >>> f.set_content(content_hash("def f(x): return g(x) * 2"))
    >>> f.depend("g", g.digest)
    >>> f.depend("numpy", "1.26.4")          # a library: any version id
    >>> sorted(f.depends)
    ['g', 'numpy']

Its `digest` is the hash of its content and every pinned version (not the
names: those are only for finding what to re-pin), so it changes when
the thing changes or when it is re-pinned to a new version of something
it uses. That is what makes it reactive: change `g`, and `f`'s pin on it
is stale; re-pin it, and `f` has a new digest, so whatever uses `f` is
stale in turn. `propagate` does that through a whole set at once.

The graph work (digests, components, the plan) is the Rust core's
(`fancy_core::dependent`), the reference.

A digest is a pedigree: it names the thing and, through its pins, every
version of everything it was made from, however indirectly.

Things that use each other in a cycle (mutual recursion; a method that
names its own class) can't pin each other's digests, since each would
contain the other. Inside a cycle they pin a component hash instead: one
hash of every member's content and outside pins, so a change to any
member, or to anything any member uses, reaches them all.

Being a Value, a Dependent is versioned and syncs like one. Each pin is
its own edit (`set_in(["depends", name], ...)`), so two replicas pinning
different names both keep theirs; pinning the same name, the later wins.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from fancy_types.change import OrderKey, clock_order
from fancy_types import _core
from fancy_types.hashing import Hash, content_hash
from fancy_types.lists import as_list
from fancy_types.value import Value

Name = str
"""What a dependent calls something it uses: "g", "numpy"."""

Pins = Mapping[Name, "Hash | None"]
"""Names and versions (hashes). None means the name is gone."""

EMPTY = {"content": None, "depends": {}}


def source_hash(obj: Any) -> Hash:
    """The hash of a function's or class's source code.

    Raises:
        OSError, TypeError: If its source can't be found.
    """
    return content_hash(inspect.getsource(obj))


def digest_of(content: Hash | None, depends: Pins) -> Hash:
    """A dependent's pedigree: the digest of `{"content": content,
    "depends": its pinned versions, sorted}` as a value. The names aren't
    in it (they only find what to re-pin); a pin that's None is gone."""
    return _core.digest_of(content, list(depends.values()))


class Node(Protocol):
    """Anything with content and pins: a Dependent, or a plain Spec."""

    @property
    def content(self) -> Hash | None: ...

    @property
    def depends(self) -> Mapping[Name, Hash]: ...


@dataclass(frozen=True)
class Spec:
    """A content hash and pins as plain data: what a Dependent should be."""

    content: Hash | None
    depends: Mapping[Name, Hash] = field(default_factory=dict)

    @property
    def digest(self) -> Hash:
        return digest_of(self.content, self.depends)


@dataclass(frozen=True)
class Drift:
    """A pin that no longer matches what it names."""

    pinned: Hash | None
    """The version the dependent was made against; None if it's new."""
    current: Hash | None
    """The version there is now; None if it's gone."""


def drift(pinned: Mapping[Name, Hash], current: Pins) -> dict[Name, Drift]:
    """The pins that differ from `current`. A name `current` doesn't
    mention isn't judged; one mapped to None is gone."""
    return {
        name: Drift(pin, current[name])
        for name, pin in pinned.items()
        if name in current and current[name] != pin
    }


def pin_changes(before: Mapping[Name, Hash], after: Mapping[Name, Hash]):
    """Every pin that differs between two sets of pins: changed, new
    (pinned None), or gone (current None)."""
    names = sorted({*before, *after})
    return {
        n: Drift(before.get(n), after.get(n))
        for n in names
        if before.get(n) != after.get(n)
    }


class Dependent(Value):
    """A thing's content hash and the hashes of what it depends on.

    Every replica starts empty, so all of them converge; set the content
    and pins with edits.

    Args:
        replica: This replica's name.
        order: The order changes apply in (see Versioned).
    """

    def __init__(self, *, replica: str, order: OrderKey = clock_order):
        super().__init__(EMPTY, replica=replica, order=order)

    # --- reading ---

    @property
    def content(self) -> Hash | None:
        """The hash of the thing itself."""
        return self._current()["content"]

    @property
    def depends(self) -> dict[Name, Hash]:
        """Each name it uses, and the version it's pinned to."""
        return dict(self._current()["depends"])

    @property
    def digest(self) -> Hash:
        """Its pedigree: the hash of its content and all its pins."""
        state = self._current()
        return digest_of(state["content"], state["depends"])

    def spec(self) -> Spec:
        state = self._current()
        # Copied: the log steps its state in place, so a kept dict would change.
        return Spec(state["content"], dict(state["depends"]))

    def stale(self, current: Pins) -> dict[Name, Drift]:
        """The pins that differ from `current` versions (see `drift`)."""
        return drift(self.depends, current)

    # --- writing ---

    def set_content(self, digest: Hash | None) -> None:
        if digest != self.content:
            self.set_in(["content"], digest)

    def depend(self, name: Name, digest: Hash) -> None:
        """Pins `name` to a version (an edit only if it changes it)."""
        if self.depends.get(name) != digest:
            self.set_in(["depends", name], digest)

    def depend_all(self, pins: Pins) -> None:
        for name, digest in pins.items():
            self.depend(name, digest)

    def forget(self, names: Name | Iterable[Name]) -> None:
        """Stops depending on one name or several."""
        held = self.depends
        for name in as_list(names):
            if name in held:
                self.delete_in(["depends", name])

    def update(self, current: Pins) -> dict[Name, Drift]:
        """Re-pins the stale names to their current versions; a name now
        gone is forgotten. Returns what changed."""
        found = self.stale(current)
        for name, d in found.items():
            if d.current is None:
                self.forget(name)
            else:
                self.depend(name, d.current)
        return found

    def become(self, spec: Node) -> dict[Name, Drift]:
        """Makes its content and pins exactly `spec`'s: pins it lacks are
        forgotten. Returns the pins that changed."""
        before = self.depends
        self.set_content(spec.content)
        self.forget([name for name in before if name not in spec.depends])
        self.depend_all(spec.depends)
        return pin_changes(before, spec.depends)


# ===================================================================
# A set of dependents: the reactive part
# ===================================================================


def as_tuples(nodes: Mapping[Name, Node]) -> dict[Name, tuple]:
    """Nodes as the core takes them: name -> (content, pins)."""
    return {name: (node.content, dict(node.depends)) for name, node in nodes.items()}


def uses(nodes: Mapping[Name, Node], name: Name) -> list[Name]:
    """The names `name` pins that are themselves in `nodes`."""
    return sorted(n for n in nodes[name].depends if n in nodes)


def components(nodes: Mapping[Name, Node]) -> list[list[Name]]:
    """The nodes grouped into strongly connected components (a cycle, or
    one node), each after the components it uses (Tarjan's algorithm,
    without recursion, so deep chains are fine)."""
    return _core.components(as_tuples(nodes))


def cyclic(nodes: Mapping[Name, Node], members: list[Name]) -> bool:
    """Whether a component is a cycle: more than one member, or one that
    pins itself."""
    return len(members) > 1 or members[0] in nodes[members[0]].depends


def dependency_order(nodes: Mapping[Name, Node]) -> list[Name]:
    """The names, each after the ones it uses (cycles kept together)."""
    return [name for members in components(nodes) for name in members]


def component_hash(
    nodes: Mapping[Name, Node], members: list[Name], current: Pins
) -> Hash:
    """One hash for a cycle: every member's content and outside pins."""
    return _core.component_hash(as_tuples(nodes), list(members), dict(current))


def plan(nodes: Mapping[Name, Node], external: Pins = {}) -> dict[Name, Spec]:
    """What every node should be. Its content stays; each pin on another
    node is set to that node's planned digest (or, inside a cycle, the
    cycle's component hash); each pin on an `external` name is set to that
    version, or dropped if it's None. Pins on names in neither are kept as
    they are. Nothing is written."""
    planned = _core.plan(as_tuples(nodes), dict(external))
    return {name: Spec(content, depends) for name, (content, depends) in planned}


def digests(nodes: Mapping[Name, Node]) -> dict[Name, Hash]:
    return {name: digest_of(n.content, n.depends) for name, n in nodes.items()}


def stale(
    nodes: Mapping[Name, Node], external: Pins = {}
) -> dict[Name, dict[Name, Drift]]:
    """Each node's pins that differ from the plan."""
    planned = plan(nodes, external)
    found = {
        name: pin_changes(node.depends, planned[name].depends)
        for name, node in nodes.items()
    }
    return {name: d for name, d in found.items() if d}


def propagate(
    nodes: Mapping[Name, Dependent], external: Pins = {}
) -> dict[Name, dict[Name, Drift]]:
    """Re-pins every stale dependent to the plan, so a change reaches
    everything that uses it, however indirectly. Returns what each
    re-pinned dependent changed."""
    planned = plan(nodes, external)
    changed = {name: nodes[name].become(spec) for name, spec in planned.items()}
    return {name: d for name, d in changed.items() if d}
