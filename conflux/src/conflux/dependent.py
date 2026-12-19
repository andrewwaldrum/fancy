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

Its `digest` is the hash of its content and every pin, so it changes when
the thing changes or when it is re-pinned to a new version of something
it uses. That is what makes it reactive: change `g`, and `f`'s pin on it
is stale; re-pin it, and `f` has a new digest, so whatever uses `f` is
stale in turn. `propagate` does that through a whole set, in dependency
order.

Being a Value, a Dependent is versioned and syncs like one. Each pin is
its own edit (`set_in(["depends", name], ...)`), so two replicas pinning
different names both keep theirs; pinning the same name, the later wins.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from conflux.cfdt import Hash, OrderKey, Value, clock_order

Name = str
"""What a dependent calls something it uses: "g", "numpy"."""

Pins = Mapping[Name, Hash]
"""Each name a dependent uses, and the version (hash) it was made against."""

EMPTY = {"content": None, "depends": {}}


def content_hash(content: str | bytes) -> Hash:
    """The SHA-256 of some content (text is encoded as UTF-8)."""
    data = content.encode() if isinstance(content, str) else content
    return sha256(data).hexdigest()


def source_hash(obj: Any) -> Hash:
    """The hash of a function's or class's source code.

    Raises:
        OSError, TypeError: If its source can't be found.
    """
    return content_hash(inspect.getsource(obj))


@dataclass(frozen=True)
class Drift:
    """A pin that no longer matches what it names."""

    pinned: Hash
    """The version the dependent was made against."""
    current: Hash | None
    """The version there is now; None if it's gone."""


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
        return self.value["content"]

    @property
    def depends(self) -> dict[Name, Hash]:
        """Each name it uses, and the version it's pinned to."""
        return dict(self.value["depends"])

    @property
    def digest(self) -> Hash:
        """Its identity: the hash of its content and all its pins."""
        state = self.value
        return content_hash(json.dumps(state, sort_keys=True, separators=(",", ":")))

    def stale(self, current: Pins) -> dict[Name, Drift]:
        """The pins that differ from `current` versions. A name `current`
        doesn't mention isn't judged; one mapped to None is gone."""
        return {
            name: Drift(pinned, current[name])
            for name, pinned in self.depends.items()
            if name in current and current[name] != pinned
        }

    # --- writing ---

    def set_content(self, digest: Hash) -> None:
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
        for name in [names] if isinstance(names, str) else names:
            if name in held:
                self.delete_in(["depends", name])

    def update(self, current: Pins) -> dict[Name, Drift]:
        """Re-pins the stale names to their current versions; a name now
        gone is forgotten. Returns what changed."""
        drift = self.stale(current)
        for name, d in drift.items():
            if d.current is None:
                self.forget(name)
            else:
                self.depend(name, d.current)
        return drift


# ===================================================================
# A set of dependents: the reactive part
# ===================================================================


def digests(nodes: Mapping[Name, Dependent]) -> dict[Name, Hash]:
    return {name: node.digest for name, node in nodes.items()}


def dependency_order(nodes: Mapping[Name, Dependent]) -> list[Name]:
    """The names with each after the ones it depends on (pins to names not
    in `nodes`, such as libraries, are ignored).

    Raises:
        ValueError: If they depend on each other in a cycle: their digests
            would each include the other's, so none could be pinned.
    """
    done: dict[Name, None] = {}

    def visit(name: Name, path: tuple[Name, ...]) -> None:
        if name in done:
            return
        if name in path:
            cycle = " -> ".join([*path[path.index(name) :], name])
            raise ValueError(f"dependency cycle: {cycle}")
        for used in sorted(nodes[name].depends):
            if used in nodes:
                visit(used, (*path, name))
        done[name] = None

    for name in sorted(nodes):
        visit(name, ())
    return list(done)


def stale(
    nodes: Mapping[Name, Dependent], external: Pins = {}
) -> dict[Name, dict[Name, Drift]]:
    """Each dependent's pins that no longer match: the other dependents'
    digests now, and the `external` versions given (libraries, files)."""
    current = {**external, **digests(nodes)}
    found = {name: node.stale(current) for name, node in nodes.items()}
    return {name: drift for name, drift in found.items() if drift}


def propagate(
    nodes: Mapping[Name, Dependent], external: Pins = {}
) -> dict[Name, dict[Name, Drift]]:
    """Re-pins every stale dependent, in dependency order, so a change
    reaches everything that uses it, however indirectly. Returns what each
    re-pinned dependent changed.

    Raises:
        ValueError: On a dependency cycle.
    """
    changed = {}
    for name in dependency_order(nodes):
        current = {**external, **{n: nodes[n].digest for n in nodes if n != name}}
        drift = nodes[name].update(current)
        if drift:
            changed[name] = drift
    return changed
