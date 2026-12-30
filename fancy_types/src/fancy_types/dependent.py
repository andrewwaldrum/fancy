"""Dependent: a Value that records exactly what something depends on.

A Dependent describes one thing (a function, a module, a file) by the
hash of its own content and, for each name it uses, the hash of the
version it was made against:

    >>> g = Dependent(replica="a")
    >>> g.set_content(object_id("blob", "def g(x): return x + 1"))
    >>> f = Dependent(replica="a")
    >>> f.set_content(object_id("blob", "def f(x): return g(x) * 2"))
    >>> f.depend("g", g.hash)
    >>> f.depend("numpy", "1.26.4")          # a library: any version id
    >>> sorted(f.depends)
    ['g', 'numpy']

Its `hash` is the hash of its content and every pinned version (not the
names: those are only for finding what to re-pin), so it changes when
the thing changes or when it is re-pinned to a new version of something
it uses. That is what makes it reactive: change `g`, and `f`'s pin on it
is stale; re-pin it, and `f` has a new hash, so whatever uses `f` is
stale in turn. `plan_updates` says what a whole set should be, and each one's
`become` makes it so:

    >>> for name, spec in plan_updates(nodes, {"numpy": "2.0"}).items():
    ...     nodes[name].become(spec)

The graph work (hashes, components, the plan) is the Rust core's
(`fancy_core::dependent`), the reference.

A hash is a pedigree: it names the thing and, through its pins, every
version of everything it was made from, however indirectly.

Things that use each other in a cycle (mutual recursion; a method that
names its own class) can't pin each other's hashes, since each would
contain the other. Inside a cycle they pin a component hash instead: one
hash of every member's content and outside pins, so a change to any
member, or to anything any member uses, reaches them all.

Being a Value, a Dependent is versioned and syncs like one. Each pin is
its own edit (`set_in(["depends", name], ...)`), so two replicas pinning
different names both keep theirs; pinning the same name, the later wins.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from fancy_types.change import OrderKey, clock_order
from fancy_types import _core
from fancy_types.hashing import Hash
from fancy_types.lists import as_list
from fancy_types.value import Value

Name = str
"""What a dependent calls something it uses: "g", "numpy"."""

Pins = Mapping[Name, "Hash | None"]
"""Names and versions (hashes). None means the name is gone."""

EMPTY = {"content": None, "depends": {}}


def hash_of_node(content: Hash | None, depends: Pins) -> Hash:
    """A dependent's pedigree: the hash of `{"content": content,
    "depends": its pinned versions, sorted}` as a value. The names aren't
    in it (they only find what to re-pin); a pin that's None is gone."""
    return _core.hash_of_node(content, list(depends.values()))


class Node(Protocol):
    """Anything with content and pins: a Dependent, or a plain NodeSpec."""

    @property
    def content(self) -> Hash | None: ...

    @property
    def depends(self) -> Mapping[Name, Hash]: ...


@dataclass(frozen=True)
class NodeSpec:
    """A content hash and pins as plain data: what a Dependent should be."""

    content: Hash | None
    depends: Mapping[Name, Hash] = field(default_factory=dict)

    @property
    def hash(self) -> Hash:
        return hash_of_node(self.content, self.depends)


@dataclass(frozen=True)
class Drift:
    """A pin that changed."""

    pinned: Hash | None
    """The version it was pinned to; None if it's new."""
    current: Hash | None
    """The version it's pinned to now; None if it's gone."""


def pin_changes(
    before: Mapping[Name, Hash], after: Mapping[Name, Hash]
) -> dict[Name, Drift]:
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
        return self.log.current_state()["content"]

    @property
    def depends(self) -> dict[Name, Hash]:
        """Each name it uses, and the version it's pinned to."""
        return dict(self.log.current_state()["depends"])

    @property
    def hash(self) -> Hash:
        """Its pedigree: the hash of its content and all its pins."""
        state = self.log.current_state()
        return hash_of_node(state["content"], state["depends"])

    def spec(self) -> NodeSpec:
        state = self.log.current_state()
        # Copied: the log steps its state in place, so a kept dict would change.
        return NodeSpec(state["content"], dict(state["depends"]))

    # --- writing ---

    def set_content(self, hash: Hash | None) -> None:
        if hash != self.content:
            self.set_in(["content"], hash)

    def depend(self, name: Name, hash: Hash) -> None:
        """Pins `name` to a version (an edit only if it changes it)."""
        if self.depends.get(name) != hash:
            self.set_in(["depends", name], hash)

    def forget(self, names: Name | Iterable[Name]) -> None:
        """Stops depending on one name or several."""
        held = self.depends
        for name in as_list(names):
            if name in held:
                self.delete_in(["depends", name])

    def become(self, spec: Node) -> dict[Name, Drift]:
        """Makes its content and pins exactly `spec`'s: pins it lacks are
        forgotten. Returns the pins that changed."""
        before = self.depends
        self.set_content(spec.content)
        self.forget([name for name in before if name not in spec.depends])
        for name, hash in spec.depends.items():
            self.depend(name, hash)
        return pin_changes(before, spec.depends)


# region: a set of dependents, the reactive part


def find_components(nodes: Mapping[Name, Node]) -> list[list[Name]]:
    """The nodes grouped into strongly connected components (a cycle, or
    one node), each after the components it uses (Tarjan's algorithm,
    without recursion, so deep chains are fine)."""
    return _core.find_components(nodes)


def dependency_order(nodes: Mapping[Name, Node]) -> list[Name]:
    """The names, each after the ones it uses (cycles kept together)."""
    return [name for members in find_components(nodes) for name in members]


def component_hash(
    nodes: Mapping[Name, Node], members: list[Name], current: Pins
) -> Hash:
    """One hash for a cycle: every member's content and outside pins."""
    return _core.component_hash(nodes, list(members), dict(current))


def plan_updates(
    nodes: Mapping[Name, Node], external: Pins = {}
) -> dict[Name, NodeSpec]:
    """What every node should be. Its content stays; each pin on another
    node is set to that node's planned hash (or, inside a cycle, the
    cycle's component hash); each pin on an `external` name is set to that
    version, or dropped if it's None. Pins on names in neither are kept as
    they are. Nothing is written: each node's `become` makes it so."""
    planned = _core.plan_updates(nodes, dict(external))
    return {name: NodeSpec(content, depends) for name, (content, depends) in planned}


# endregion
